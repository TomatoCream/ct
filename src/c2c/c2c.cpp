// ct-core test kind "c2c": the core-to-core hand-off floor (plan 004 §10.3).
//
// Thread A (cpu_a) writes `lines` cache lines, the first u64 of line 0 last
// (a release store, like the ring's inline commit word). Thread B (cpu_b)
// spins on that word, reads every line, then answers on its own line. A
// times the round trip; one-way = round trip / 2. lines = 1 is a plain
// one-line ping-pong; more lines = the ideal ring at that message size.
//
// Params: cpu_a, cpu_b, lines, round_trips (0 = auto), warmup, cpus (matrix:
// every pair of these CPUs, matrix_round_trips each), out, run_id.
#include "c2c.hpp"

#include <pthread.h>
#include <sched.h>
#include <sys/stat.h>

#include <atomic>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <thread>
#include <vector>

#include "../ring/hist.hpp"
#include "timing.hpp"

namespace ct {

namespace {

struct Params {
  std::string run_id = "r0000-manual", out = ".", placement;
  int cpu_a = -1, cpu_b = -1;
  size_t lines = 1, round_trips = 0, warmup = 10000, matrix_round_trips = 20000;
  std::vector<int> cpus;
};

Params parse(const ArgMap& kv) {
  Params p;
  for (const auto& [k, v] : kv) {
    try {
      if (k == "run_id") p.run_id = v;
      else if (k == "out") p.out = v;
      else if (k == "placement") p.placement = v;
      else if (k == "cpu_a") p.cpu_a = std::stoi(v);
      else if (k == "cpu_b") p.cpu_b = std::stoi(v);
      else if (k == "lines") p.lines = parse_size(v);
      else if (k == "round_trips") p.round_trips = parse_size(v);
      else if (k == "warmup") p.warmup = parse_size(v);
      else if (k == "matrix_round_trips") p.matrix_round_trips = parse_size(v);
      else if (k == "cpus") {
        size_t i = 0;
        while (i < v.size()) {
          size_t j = v.find(',', i);
          if (j == std::string::npos) j = v.size();
          if (j > i) p.cpus.push_back(std::stoi(v.substr(i, j - i)));
          i = j + 1;
        }
      } else if (k == "cpu" || k == "perf" || k == "events" || k == "repeats" || k == "pages") {
        // the runner's common keys; c2c pins its own two threads
      } else finish(1, "failed", "c2c: unknown argument --" + k);
    } catch (const std::exception& e) {
      finish(1, "failed", "bad value for --" + k + ": " + v + " (" + e.what() + ")");
    }
  }
  return p;
}

struct alignas(64) Line {
  uint64_t w[8];
};

struct Pair {
  Line* data = nullptr;          // `lines` lines, A -> B
  alignas(128) uint64_t pong = 0; // B -> A, its own 128 B pair
  char pad[120];
};

bool pin(int cpu) {
  cpu_set_t s;
  CPU_ZERO(&s);
  CPU_SET(cpu, &s);
  return pthread_setaffinity_np(pthread_self(), sizeof s, &s) == 0;
}

struct Result {
  ring::Hist one_way; // ns
  bool ok = true;
  std::string error;
};

// Runs warmup + n round trips between cpu_a (this thread) and cpu_b.
void ping_pong(int cpu_a, int cpu_b, size_t lines, size_t warmup, size_t n, double ns_per_tick, Result& res) {
  Pair* pr = new Pair();
  std::atomic<int> go{0};
  std::atomic<uint64_t> sink{0};
  const size_t total = warmup + n;
  std::thread tb([&] {
    if (!pin(cpu_b)) {
      go.store(-1);
      return;
    }
    go.store(1);
    while (go.load() != 2) {
    }
    uint64_t acc = 0;
    for (uint64_t i = 1; i <= total; ++i) {
      while (__atomic_load_n(&pr->data[0].w[0], __ATOMIC_ACQUIRE) != i) {
      }
      for (size_t l = 0; l < lines; ++l)
        for (int k = 0; k < 8; ++k) acc += pr->data[l].w[k];
      __atomic_store_n(&pr->pong, i, __ATOMIC_RELEASE);
    }
    sink.store(acc);
  });
  if (!pin(cpu_a)) {
    res.ok = false;
    res.error = "pin cpu_a " + std::to_string(cpu_a) + " failed";
  }
  pr->data = static_cast<Line*>(std::aligned_alloc(4096, (lines * sizeof(Line) + 4095) / 4096 * 4096));
  std::memset(pr->data, 0, lines * sizeof(Line)); // first touch on A
  while (go.load() == 0) {
  }
  if (go.load() < 0) {
    res.ok = false;
    res.error = "pin cpu_b " + std::to_string(cpu_b) + " failed";
    tb.join();
    std::free(pr->data);
    delete pr;
    return;
  }
  go.store(2);
  for (uint64_t i = 1; i <= total; ++i) {
    const uint64_t t0 = __rdtsc();
    for (size_t l = 1; l < lines; ++l)
      for (int k = 0; k < 8; ++k) pr->data[l].w[k] = i;
    for (int k = 1; k < 8; ++k) pr->data[0].w[k] = i;
    __atomic_store_n(&pr->data[0].w[0], i, __ATOMIC_RELEASE);
    while (__atomic_load_n(&pr->pong, __ATOMIC_ACQUIRE) != i) {
    }
    const uint64_t t1 = __rdtsc();
    if (i > warmup) res.one_way.record(uint64_t(double(t1 - t0) * ns_per_tick * 0.5));
  }
  tb.join();
  std::free(pr->data);
  delete pr;
}

J hist_json(const ring::Hist& h) {
  J j = J::obj();
  j.set("count", h.count()).set("mean", h.mean()).set("min", h.min()).set("p50", h.quantile(0.5));
  j.set("p90", h.quantile(0.9)).set("p99", h.quantile(0.99)).set("p999", h.quantile(0.999)).set("max", h.max());
  return j;
}

} // namespace

int run_c2c(const ArgMap& args) {
  const Params P = parse(args);
  if (P.lines < 1 || P.lines > 65536) finish(1, "failed", "lines must be 1..65536");
  const double hz = calibrate_tsc_hz_median(5, 100);
  const double nspt = 1e9 / hz;
  mkdir(P.out.c_str(), 0755);
  J sum = J::obj();
  sum.set("status", "ok").set("reason", J()).set("test", "c2c").set("run_id", P.run_id).set("tsc_hz", hz);
  sum.set("lines", P.lines).set("placement", P.placement);

  if (!P.cpus.empty()) { // matrix
    std::ofstream f(P.out + "/matrix.csv");
    f << "cpu_a,cpu_b,one_way_min_ns,one_way_p50_ns,one_way_p99_ns\n";
    size_t pairs = 0;
    for (size_t a = 0; a < P.cpus.size(); ++a)
      for (size_t b = 0; b < P.cpus.size(); ++b) {
        if (a == b) continue;
        Result r;
        ping_pong(P.cpus[a], P.cpus[b], P.lines, P.warmup / 10, P.matrix_round_trips, nspt, r);
        if (!r.ok) finish(1, "failed", r.error);
        f << P.cpus[a] << ',' << P.cpus[b] << ',' << r.one_way.min() << ',' << r.one_way.quantile(0.5) << ','
          << r.one_way.quantile(0.99) << '\n';
        ++pairs;
      }
    sum.set("pairs", pairs).set("matrix_file", "matrix.csv").set("round_trips", P.matrix_round_trips);
    J cl = J::arr();
    for (int c : P.cpus) cl.push(c);
    sum.set("cpus", cl);
    J reps = J::arr();
    reps.push(J::obj().set("pairs", pairs));
    sum.set("repeats", reps);
    std::cout << sum.dump() << std::endl;
    return 0;
  }

  if (P.cpu_a < 0 || P.cpu_b < 0) finish(1, "failed", "c2c needs --cpu_a and --cpu_b (or --cpus for a matrix)");
  size_t n = P.round_trips;
  if (!n) n = std::max<size_t>(20000, size_t{1000000} / P.lines);
  Result r;
  ping_pong(P.cpu_a, P.cpu_b, P.lines, P.warmup, n, nspt, r);
  if (!r.ok) finish(1, "failed", r.error);
  r.one_way.write_csv(P.out + "/hist_one_way.csv");
  sum.set("cpu_a", P.cpu_a).set("cpu_b", P.cpu_b).set("round_trips", n);
  J reps = J::arr();
  reps.push(J::obj().set("one_way", hist_json(r.one_way)));
  sum.set("repeats", reps).set("build", version_json());
  std::cout << sum.dump() << std::endl;
  return 0;
}

} // namespace ct
