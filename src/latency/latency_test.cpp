// ct-core test kind "latency": pointer chasing through one random cycle.
//
// Params: buffer_size, hops, repeats, pages (4k | thp | 2m), perf (off |
// counters), cpu, out, run_id, events. One run = alloc + build the cycle,
// one warmup traversal of every line, then `repeats` timed chases of `hops`.
#include "latency_test.hpp"

#include <sched.h>
#include <sys/stat.h>

#include <fstream>

#include "latency.hpp"
#include "proc.hpp"
#include "timing.hpp"

namespace ct {

namespace {

struct Params {
  std::string run_id = "r0000-manual";
  size_t buffer_size = 1 << 20;
  size_t hops = size_t{1} << 23;
  int repeats = 3;
  std::string pages = "thp";
  std::string perf = "counters";
  int cpu = -1;
  std::string out = ".";
  std::string events;
};

Params parse(const ArgMap& kv) {
  Params p;
  for (const auto& [k, v] : kv) {
    try {
      if (k == "run_id") p.run_id = v;
      else if (k == "buffer_size") p.buffer_size = parse_size(v);
      else if (k == "hops") p.hops = parse_size(v);
      else if (k == "repeats") p.repeats = std::stoi(v);
      else if (k == "pages") p.pages = v;
      else if (k == "perf") p.perf = v;
      else if (k == "cpu") p.cpu = std::stoi(v);
      else if (k == "out") p.out = v;
      else if (k == "events") p.events = v;
      else finish(1, "failed", "latency: unknown argument --" + k);
    } catch (const std::exception& e) {
      finish(1, "failed", "bad value for --" + k + ": " + v + " (" + e.what() + ")");
    }
  }
  return p;
}

} // namespace

int run_latency(const ArgMap& args) {
  const Params P = parse(args);
  if (P.cpu >= 0)
    if (auto e = pin_to_cpu(P.cpu); !e.empty()) finish(1, "failed", e);
  if (P.buffer_size < latency::kCacheLine || P.buffer_size % latency::kCacheLine)
    finish(2, "skipped", "buffer_size must be a multiple of 64 and >= 64");
  if (P.hops < 1 || P.repeats < 1) finish(1, "failed", "hops and repeats must be >= 1");
  if (P.pages != "4k" && P.pages != "thp" && P.pages != "2m") finish(2, "skipped", "latency supports pages 4k, thp, 2m");

  const double tsc_hz = calibrate_tsc_hz();
  const double ns_per_tsc = 1e9 / tsc_hz;
  Counters ctr;
  if (P.perf == "counters") ctr.open(parse_events(P.events));

  const size_t n = P.buffer_size / latency::kCacheLine;
  latency::Buffer buf;
  const uint64_t t_alloc = tsc_start();
  if (auto e = latency::alloc_lines(buf, n, P.pages); !e.empty()) finish(2, "skipped", e);
  latency::build_cycle(buf.lines, n, 0x9e3779b97f4a7c15ull ^ n);
  const uint64_t t_built = tsc_end();
  latency::Line* p = latency::chase(buf.lines, n); // warmup: touch every line once
  const uint64_t t_warm = tsc_end();
  const uint64_t huge = smaps_huge_bytes(buf.lines);
  const size_t mapped = buf.mapped;

  J reps = J::arr();
  for (int r = 0; r < P.repeats; ++r) {
    Sample s0, s1;
    const Rusage ru0 = rusage_now();
    if (ctr.enabled) ctr.sample_all(s0);
    const uint64_t t0 = tsc_start();
    p = latency::chase(p, P.hops);
    const uint64_t t1 = tsc_end();
    if (ctr.enabled) ctr.sample_all(s1);
    const Rusage ru = rusage_now() - ru0;
    J j = J::obj();
    j.set("repeat", r).set("hops", P.hops).set("tsc_cycles", t1 - t0).set("ns", uint64_t(double(t1 - t0) * ns_per_tsc));
    for (int k = 0; k < kSlots; ++k) j.set(kSlotNames[k], ctr.enabled && s1.have[k] ? J(s1.v[k] - s0.v[k]) : J());
    j.set("minflt", ru.minflt).set("nivcsw", ru.nivcsw);
    reps.push(j);
  }
  asm volatile("" : : "r"(p) : "memory");
  latency::free_lines(buf);
  ctr.finish();

  J events = J::arr();
  for (const auto& c : ctr.ctrs) {
    J e = J::obj();
    e.set("slot", kSlotNames[c.spec.slot]).set("name", c.spec.name).set("ok", c.fd >= 0);
    e.set("error", c.error.empty() ? J() : J(c.error)).set("multiplexed", c.multiplexed);
    events.push(e);
  }
  mkdir(P.out.c_str(), 0755);
  {
    J cf = J::obj();
    cf.set("run_id", P.run_id).set("events", events);
    std::ofstream(P.out + "/counters.json") << cf.dump() << '\n';
  }

  J sum = J::obj();
  sum.set("status", "ok").set("reason", J()).set("test", "latency").set("run_id", P.run_id);
  J params = J::obj();
  params.set("test", "latency").set("buffer_size", P.buffer_size).set("hops", P.hops).set("repeats", P.repeats);
  params.set("pages", P.pages).set("perf", P.perf);
  sum.set("params", params).set("cpu", sched_getcpu()).set("tsc_hz", tsc_hz);
  sum.set("lines", n).set("mapped_bytes", mapped);
  sum.set("huge_bytes", huge);
  sum.set("build_ns", uint64_t(double(t_built - t_alloc) * ns_per_tsc)).set("warmup_ns", uint64_t(double(t_warm - t_built) * ns_per_tsc));
  sum.set("counters", events).set("build", version_json()).set("repeats", reps);
  std::cout << sum.dump() << std::endl;
  return 0;
}

} // namespace ct
