// ct-core test kind "ring": one writer or one reader process (plan 004).
//
// Started by the node agent (ct agent), never by hand in a testsuite:
//
//   worker -> agent   READY {...}
//   agent  -> worker  START <realtime_ns>
//   worker -> agent   DONE {...summary...}
//
// stdout carries only these lines; diagnostics go to stderr. Result files
// (time series, histograms) go to --out.
#include "ring_worker.hpp"

#include <poll.h>
#include <sched.h>
#include <sys/stat.h>
#include <time.h>

#include <cmath>
#include <cstdio>
#include <iostream>
#include <memory>
#include <set>
#include <vector>

#include "core.hpp"
#include "hist.hpp"
#include "media.hpp"
#include "msg.hpp"
#include "proc.hpp"
#include "shm_ring.hpp"
#include "timing.hpp"

namespace ct {

using namespace ring;

namespace {

[[noreturn]] void done_exit(int code, const std::string& status, const std::string& reason) {
  J j = J::obj();
  j.set("status", status).set("reason", reason);
  std::cout << "DONE " << j.dump() << std::endl;
  std::exit(code);
}
[[noreturn]] void fail(const std::string& r) { done_exit(1, "failed", r); }
[[noreturn]] void skip(const std::string& r) { done_exit(2, "skipped", r); }

std::vector<std::string> split(const std::string& s, char sep = ',') {
  std::vector<std::string> out;
  size_t i = 0;
  while (i <= s.size()) {
    size_t j = s.find(sep, i);
    if (j == std::string::npos) j = s.size();
    if (j > i) out.push_back(s.substr(i, j - i));
    i = j + 1;
  }
  return out;
}

// Keys the controller passes that this worker does not use (other media, driver-side, Python-side).
const std::set<std::string> kIgnored = {
    "test", "repeats", "repeat", "placement", "writers", "readers_total", "skip_first_core", "subscribe",
    "cpus_writers", "cpus_readers", "cpus_driver", "threading", "idle", "mtu", "socket_buf", "udp_port_base",
    "ws_port_base", "aeron_dir", "term_length", "ws_batch", "ws_max_backpressure", "policy", "overwrite_margin",
    "drain_timeout_ms_driver"};

struct Params {
  std::string run_id = "r0000-manual", out = ".", role, medium = "shm", events, perf = "counters";
  int cpu = -1, id = 0;
  size_t msg_size = 64, bytes = size_t{1} << 30, warmup_bytes = size_t{128} << 20;
  double max_s = 10, rate = 0; // rate 0 = max
  uint32_t interval_ms = 100, drain_timeout_ms = 3000, dead_reader_ms = 2000;
  int poll_limit = 64;
  std::string read_mode = "checksum", fill = "memset";
  RingConfig rc;
  // writer
  std::string ring_path;
  // reader
  std::vector<std::string> ring_paths;
  std::vector<int> streams;
  uint32_t cursor = 0, cursor_every = 1;
  std::vector<uint32_t> cursors; // per stream; default: `cursor` for every stream
  MediaParams mp; // aeron / uws
};

Params parse(const ArgMap& kv) {
  Params p;
  std::string commit = "slot", framing = "inline";
  for (const auto& [k, v] : kv) {
    try {
      if (k == "run_id") p.run_id = v;
      else if (k == "out") p.out = v;
      else if (k == "role") p.role = v;
      else if (k == "id") p.id = std::stoi(v);
      else if (k == "cpu") p.cpu = std::stoi(v);
      else if (k == "medium") p.medium = v;
      else if (k == "events") p.events = v;
      else if (k == "perf") p.perf = v;
      else if (k == "msg_size") p.msg_size = parse_size(v);
      else if (k == "bytes") p.bytes = parse_size(v);
      else if (k == "warmup_bytes") p.warmup_bytes = parse_size(v);
      else if (k == "max_s") p.max_s = std::stod(v);
      else if (k == "rate") p.rate = v == "max" ? 0 : double(parse_size(v));
      else if (k == "interval_ms") p.interval_ms = uint32_t(std::stoul(v));
      else if (k == "drain_timeout_ms") p.drain_timeout_ms = uint32_t(std::stoul(v));
      else if (k == "dead_reader_ms") p.dead_reader_ms = uint32_t(std::stoul(v));
      else if (k == "poll_limit") p.poll_limit = std::stoi(v);
      else if (k == "read_mode") p.read_mode = v;
      else if (k == "fill") p.fill = v;
      else if (k == "commit") commit = v;
      else if (k == "framing") framing = v;
      else if (k == "batch") p.rc.batch = uint32_t(std::stoul(v));
      else if (k == "slot_align") p.rc.slot_align = parse_size(v);
      else if (k == "ring_bytes") p.rc.ring_bytes = parse_size(v);
      else if (k == "window") p.rc.window = parse_size(v);
      else if (k == "pad_lines") p.rc.pad_lines = uint32_t(std::stoul(v));
      else if (k == "pages") p.rc.pages = v;
      else if (k == "max_readers") p.rc.max_readers = uint32_t(std::stoul(v));
      else if (k == "readers") p.rc.readers = uint32_t(std::stoul(v));
      else if (k == "cursor_every") p.cursor_every = uint32_t(std::stoul(v));
      else if (k == "ring_path") p.ring_path = v;
      else if (k == "ring_paths") p.ring_paths = split(v);
      else if (k == "streams") {
        for (const auto& s : split(v)) p.streams.push_back(std::stoi(s));
      } else if (k == "cursor") p.cursor = uint32_t(std::stoul(v));
      else if (k == "cursors") {
        for (const auto& s : split(v)) p.cursors.push_back(uint32_t(std::stoul(s)));
      }
      else if (media_param(p.mp, k, v)) {
      } else if (kIgnored.count(k)) {
      } else fail("ring: unknown argument --" + k);
    } catch (const std::exception& e) {
      fail("bad value for --" + k + ": " + v + " (" + e.what() + ")");
    }
  }
  if (commit == "slot") p.rc.commit = Commit::Slot;
  else if (commit == "batch") p.rc.commit = Commit::Batch;
  else fail("commit must be slot or batch");
  if (framing == "inline") p.rc.framing = Framing::Inline;
  else if (framing == "separate") p.rc.framing = Framing::Separate;
  else fail("framing must be inline or separate");
  if (p.rc.commit == Commit::Slot) p.rc.batch = 1;
  p.mp.ws_readers = int(p.rc.readers);
  p.rc.msg_size = p.msg_size;
  p.rc.nt = p.fill == "nt";
  return p;
}

struct Clock {
  double hz = 0, ns_per_tick = 0;
  uint64_t tsc0 = 0, rt0 = 0;
  uint64_t ns(uint64_t ticks) const { return uint64_t(double(ticks) * ns_per_tick); }
  uint64_t ticks(double ns) const { return uint64_t(ns / ns_per_tick); }
  uint64_t realtime(uint64_t tsc) const { return rt0 + uint64_t(double(int64_t(tsc - tsc0)) * ns_per_tick); }
  void anchor() {
    const uint64_t a = __rdtsc();
    rt0 = realtime_ns();
    const uint64_t b = __rdtsc();
    tsc0 = a + (b - a) / 2;
  }
};

J hist_json(const Hist& h) {
  J j = J::obj();
  j.set("count", h.count()).set("mean", h.mean()).set("min", h.min());
  j.set("p50", h.quantile(0.5)).set("p90", h.quantile(0.9)).set("p99", h.quantile(0.99));
  j.set("p999", h.quantile(0.999)).set("p9999", h.quantile(0.9999)).set("max", h.max());
  return j;
}

// ------------------------------------------------------------------ time series

const char* kTsHeader =
    "t_ns,phase,role,id,stream,msgs,bytes,e2e_p50,e2e_p90,e2e_p99,e2e_p999,e2e_max,transit_p50,transit_p99,"
    "transit_max,wait_p50,wait_p99,wait_max,lag_p50,lag_p99,lag_max,backpressure,lost,corrupt,empty_polls,cycles,"
    "instructions,llc_miss,dtlb_miss\n";

struct CtrDelta {
  bool have[4] = {};
  uint64_t v[4] = {};
};

struct Series {
  // rows go into one pre-touched buffer: no allocation, no page fault while measuring
  std::vector<char> buf;
  size_t used = 0;
  Series() {
    buf.resize(size_t{8} << 20);
    std::memset(buf.data(), 0, buf.size());
  }
  Counters* ctr = nullptr;
  Sample prev;

  void start(Counters* c) {
    ctr = c && c->enabled ? c : nullptr;
    if (ctr) ctr->sample_hw(prev);
  }
  CtrDelta counters() {
    CtrDelta d;
    if (!ctr) return d;
    Sample cur;
    ctr->sample_hw(cur);
    const int slots[4] = {kCycles, kInstructions, kLlcMiss, kDtlbMiss};
    for (int i = 0; i < 4; ++i) {
      d.have[i] = cur.have[slots[i]];
      d.v[i] = cur.v[slots[i]] - prev.v[slots[i]];
    }
    prev = cur;
    return d;
  }

  // fixed-capacity line (no heap)
  struct Line {
    char d[1024];
    size_t n = 0;
    Line& operator+=(const char* x) {
      while (*x && n < sizeof d) d[n++] = *x++;
      return *this;
    }
    Line& operator+=(char c) {
      if (n < sizeof d) d[n++] = c;
      return *this;
    }
    size_t size() const { return n; }
    const char* data() const { return d; }
  };

  static void q(Line& s, const Hist* h, std::initializer_list<double> qs) {
    char b[48];
    for (double x : qs) {
      if (h && h->count()) {
        snprintf(b, sizeof b, ",%.1f", x >= 1.0 ? double(h->max()) : h->quantile(x));
        s += b;
      } else {
        s += ',';
      }
    }
  }

  void add(uint64_t t_ns, bool warm, char role, int id, int stream, uint64_t msgs, uint64_t bytes, const Hist* e2e,
           const Hist* transit, const Hist* wait, const Hist* lag, uint64_t bp, uint64_t lost, uint64_t corrupt,
           uint64_t empty, const CtrDelta* cd) {
    char b[160];
    snprintf(b, sizeof b, "%llu,%s,%s,%d,%d,%llu,%llu", (unsigned long long)t_ns, warm ? "warmup" : "measure",
             role == 'w' ? "writer" : "reader", id, stream, (unsigned long long)msgs, (unsigned long long)bytes);
    Line s;
    s += b;
    q(s, e2e, {0.5, 0.9, 0.99, 0.999, 1.0});
    q(s, transit, {0.5, 0.99, 1.0});
    q(s, wait, {0.5, 0.99, 1.0});
    q(s, lag, {0.5, 0.99, 1.0});
    snprintf(b, sizeof b, ",%llu,%llu,%llu,%llu", (unsigned long long)bp, (unsigned long long)lost,
             (unsigned long long)corrupt, (unsigned long long)empty);
    s += b;
    for (int i = 0; i < 4; ++i) {
      if (cd && cd->have[i]) {
        snprintf(b, sizeof b, ",%llu", (unsigned long long)cd->v[i]);
        s += b;
      } else {
        s += ',';
      }
    }
    s += '\n';
    if (used + s.size() > buf.size()) buf.resize(buf.size() * 2); // rare: very long runs
    std::memcpy(buf.data() + used, s.data(), s.size());
    used += s.size();
  }

  bool write(const std::string& path) const {
    FILE* f = std::fopen(path.c_str(), "w");
    if (!f) return false;
    std::fputs(kTsHeader, f);
    std::fwrite(buf.data(), 1, used, f);
    std::fclose(f);
    return true;
  }
};

J rusage_json(const Rusage& r) {
  J j = J::obj();
  j.set("minflt", r.minflt).set("majflt", r.majflt).set("nvcsw", r.nvcsw).set("nivcsw", r.nivcsw);
  return j;
}

J counters_json(Counters& ctr, const Sample& a, const Sample& b) {
  J j = J::obj();
  for (int k = 0; k < kSlots; ++k) j.set(kSlotNames[k], ctr.enabled && b.have[k] ? J(b.v[k] - a.v[k]) : J());
  return j;
}

J events_json(const Counters& ctr) {
  J events = J::arr();
  for (const auto& c : ctr.ctrs) {
    J e = J::obj();
    e.set("slot", kSlotNames[c.spec.slot]).set("name", c.spec.name).set("ok", c.fd >= 0);
    e.set("error", c.error.empty() ? J() : J(c.error)).set("multiplexed", c.multiplexed);
    events.push(e);
  }
  return events;
}

// Waits for "START <realtime_ns>" on stdin, calling idle() meanwhile (a uws server must
// answer handshakes; an Aeron client must keep its conductor alive), then sleeps until
// 2 ms before the start time and spins to it.
template <class I> void wait_start(Clock& C, I&& idle) {
  for (;;) {
    pollfd p{0, POLLIN, 0};
    if (::poll(&p, 1, 1) > 0) break;
    idle();
  }
  std::string line;
  if (!std::getline(std::cin, line)) fail("stdin closed before START");
  if (line.rfind("START ", 0) != 0) fail("expected START, got: " + line);
  const uint64_t t = std::stoull(line.substr(6));
  for (;;) { // idle until 2 ms before
    const uint64_t now = realtime_ns();
    if (now + 2000000 >= t) break;
    idle();
    if (t - now > 5000000) {
      timespec ts{0, 500000};
      nanosleep(&ts, nullptr);
    }
  }
  while (realtime_ns() < t) {
  }
  C.anchor();
}
void wait_start(Clock& C) {
  wait_start(C, [] {});
}

// ------------------------------------------------------------------ writer loop

struct WriterOut {
  J summary = J::obj();
};

template <class Pub>
void writer_loop(Pub& pub, const Params& P, Clock& C, Counters& ctr, J& sum) {
  const uint64_t warm_msgs = (P.warmup_bytes + P.msg_size - 1) / P.msg_size;
  const uint64_t meas_msgs = (P.bytes + P.msg_size - 1) / P.msg_size;
  const uint64_t total = warm_msgs + meas_msgs;
  const uint64_t interval = C.ticks(double(P.interval_ms) * 1e6);
  const uint64_t max_ticks = P.max_s > 0 ? C.ticks(P.max_s * 1e9) : 0;
  const uint64_t period = P.rate > 0 ? C.ticks(1e9 / P.rate) : 0;
  const uint32_t len = uint32_t(P.msg_size);
  const uint16_t wid = uint16_t(P.id);
  Fill fill;
  parse_fill(P.fill, fill);
  std::unique_ptr<uint8_t[]> stage_mem(new uint8_t[P.msg_size + 64]);
  uint8_t* stage = reinterpret_cast<uint8_t*>((reinterpret_cast<uintptr_t>(stage_mem.get()) + 63) & ~uintptr_t(63));

  auto wait_i = std::make_unique<Hist>(), lag_i = std::make_unique<Hist>();
  auto wait_r = std::make_unique<Hist>(), lag_r = std::make_unique<Hist>();
  uint64_t msgs_i = 0, bp_i = 0, bp_meas = 0, bp_total = 0;
  bool warm = warm_msgs > 0;
  bool truncated = false;
  Series ser;
  ser.start(&ctr);

  const uint64_t t0 = __rdtsc();
  uint64_t next_tick = t0 + interval;
  uint64_t t_meas0 = 0, t_meas1 = 0, meas_done = 0;
  Rusage ru0{}, ru1{};
  Sample cs0, cs1;

  auto flush_row = [&](uint64_t now) {
    CtrDelta cd = ser.counters();
    ser.add(C.realtime(now), warm, 'w', P.id, P.id, msgs_i, msgs_i * len, nullptr, nullptr, wait_i.get(), lag_i.get(),
            bp_i, 0, 0, 0, &cd);
    wait_i->reset();
    lag_i->reset();
    msgs_i = bp_i = 0;
  };
  auto tick = [&](uint64_t now) {
    flush_row(now);
    pub.tick(now);
    next_tick = now + interval;
  };
  auto begin_measure = [&](uint64_t now) {
    if (msgs_i) flush_row(now);
    warm = false;
    ru0 = rusage_now();
    if (ctr.enabled) ctr.sample_all(cs0);
    t_meas0 = now;
  };
  if (!warm) begin_measure(t0);

  uint64_t seq = 0;
  for (; seq < total; ++seq) {
    if (seq == warm_msgs && warm) begin_measure(__rdtsc());
    uint64_t t_attempt = __rdtsc();
    uint64_t t_sched = t_attempt;
    if (period) {
      t_sched = t0 + seq * period;
      while (t_attempt < t_sched) {
        pub.flush();
        if (t_attempt >= next_tick) tick(t_attempt);
        t_attempt = __rdtsc();
      }
    }
    const uint8_t b = pattern_byte(seq);
    auto fill_fn = [&](uint8_t* msg) {
      if (fill == Fill::Memcpy) {
        write_header_body(stage, t_sched, len, wid, 0);
        fill_payload(stage, len, b, Fill::Memset);
        std::memcpy(msg + 8, stage + 8, len - 8); // seq (the commit word) is the medium's
      } else {
        fill_payload(msg, len, b, fill);
        write_header_body(msg, t_sched, len, wid, 0);
      }
    };
    uint64_t t_commit = 0;
    for (;;) {
      const PubResult r = pub.publish(fill_fn, t_commit);
      if (r == PubResult::Ok) break;
      if (r == PubResult::Error) fail("publish error: " + pub.error());
      ++bp_i;
      ++bp_total;
      if (!warm) ++bp_meas;
      const uint64_t now = __rdtsc();
      if (now >= next_tick) tick(now);
    }
    const uint64_t wait = C.ns(t_commit - t_attempt), lag = C.ns(t_attempt - t_sched);
    wait_i->record(wait);
    lag_i->record(lag);
    ++msgs_i;
    if (!warm) {
      wait_r->record(wait);
      lag_r->record(lag);
      t_meas1 = t_commit;
      ++meas_done;
      if (max_ticks && t_commit - t_meas0 > max_ticks && seq + 1 < total) {
        truncated = true;
        ++seq;
        break;
      }
    }
    if (t_commit >= next_tick) tick(t_commit);
  }
  if (warm) begin_measure(__rdtsc()); // warmup only (bytes = 0)
  ru1 = rusage_now();
  if (ctr.enabled) ctr.sample_all(cs1);
  pub.flush();

  // END marker (not counted)
  const uint64_t end_seq = seq;
  const uint64_t drain = C.ticks(double(P.drain_timeout_ms) * 1e6);
  const uint64_t te = __rdtsc();
  for (;;) {
    uint64_t tc;
    auto end_fn = [&](uint8_t* msg) { write_header_body(msg, __rdtsc(), len, wid, kFlagEnd); fill_payload(msg, len, pattern_byte(end_seq), Fill::Memset); };
    const PubResult r = pub.publish(end_fn, tc);
    if (r == PubResult::Ok) break;
    if (r == PubResult::Error) fail("publish END: " + pub.error());
    const uint64_t now = __rdtsc();
    if (now >= next_tick) tick(now);
    if (now - te > drain + C.ticks(double(P.dead_reader_ms) * 1e6)) fail("END not accepted within drain_timeout_ms");
  }
  pub.flush();
  pub.drain(C.ticks(double(P.drain_timeout_ms) * 1e6));
  flush_row(__rdtsc());
  pub.tick(__rdtsc());

  ser.write(P.out + "/w" + std::to_string(P.id) + ".ts.csv");
  wait_r->write_csv(P.out + "/w" + std::to_string(P.id) + ".hist_wait.csv");
  lag_r->write_csv(P.out + "/w" + std::to_string(P.id) + ".hist_lag.csv");

  const uint64_t meas_ns = t_meas1 > t_meas0 ? C.ns(t_meas1 - t_meas0) : 0;
  sum.set("warmup_msgs", warm_msgs).set("measure_msgs_planned", meas_msgs).set("tx_msgs", meas_done);
  sum.set("tx_bytes", meas_done * len).set("measure_ns", meas_ns).set("end_seq", end_seq);
  sum.set("backpressure", bp_meas).set("backpressure_total", bp_total).set("truncated", truncated);
  sum.set("wait", hist_json(*wait_r)).set("lag", hist_json(*lag_r));
  sum.set("rusage_measure", rusage_json(ru1 - ru0)).set("counters_measure", counters_json(ctr, cs0, cs1));
}

// ------------------------------------------------------------------ reader loop

struct Stream {
  int writer = 0;
  uint64_t expect = 0;
  bool ended = false, warm = true;
  std::unique_ptr<Hist> e2e_i = std::make_unique<Hist>(), transit_i = std::make_unique<Hist>();
  std::unique_ptr<Hist> e2e_r = std::make_unique<Hist>(), transit_r = std::make_unique<Hist>();
  uint64_t msgs_i = 0, bytes_i = 0, lost_i = 0, corrupt_i = 0, empty_i = 0;
  uint64_t rx_msgs = 0, rx_bytes = 0, lost = 0, corrupt = 0, empty_polls = 0, warm_msgs_seen = 0;
  uint64_t t_first = 0, t_last = 0;
  std::string first_error;
};

template <class Sub>
void reader_loop(std::vector<Sub>& subs, const Params& P, Clock& C, Counters& ctr, J& sum) {
  const uint64_t warm_msgs = (P.warmup_bytes + P.msg_size - 1) / P.msg_size;
  const uint64_t interval = C.ticks(double(P.interval_ms) * 1e6);
  const uint64_t drain = C.ticks(double(P.drain_timeout_ms) * 1e6);
  const size_t n = subs.size();
  std::vector<Stream> st(n);
  for (size_t i = 0; i < n; ++i) {
    st[i].writer = P.streams[i];
    st[i].expect = subs[i].next();
  }
  std::unique_ptr<uint8_t[]> buf(new uint8_t[P.msg_size + 64]);
  const bool copy = P.read_mode == "copy";
  Series ser;
  ser.start(&ctr);
  size_t ended = 0;
  bool measuring = false, meas_closed = false;
  Rusage ru0{}, ru1{};
  Sample cs0, cs1;
  uint64_t t_meas0 = 0, t_meas1 = 0;

  auto flush_stream = [&](size_t i, uint64_t now, const CtrDelta* cd) {
    Stream& s = st[i];
    ser.add(C.realtime(now), s.warm, 'r', P.id, s.writer, s.msgs_i, s.bytes_i, s.e2e_i.get(), s.transit_i.get(), nullptr,
            nullptr, 0, s.lost_i, s.corrupt_i, s.empty_i, cd);
    s.e2e_i->reset();
    s.transit_i->reset();
    s.msgs_i = s.bytes_i = s.lost_i = s.corrupt_i = s.empty_i = 0;
  };
  uint64_t next_tick = __rdtsc() + interval;
  uint64_t last_progress = __rdtsc();
  auto tick = [&](uint64_t now) {
    CtrDelta cd = ser.counters();
    for (size_t i = 0; i < n; ++i) {
      if (st[i].ended && !st[i].msgs_i && !st[i].empty_i) continue;
      flush_stream(i, now, i == 0 ? &cd : nullptr);
    }
    for (auto& s : subs) s.tick(now);
    next_tick = now + interval;
    if (now - last_progress > drain) {
      for (size_t i = 0; i < n; ++i)
        if (!st[i].ended && !subs[i].writer_alive(now, drain))
          fail("writer_died: stream " + std::to_string(st[i].writer) + " silent for drain_timeout_ms");
    }
  };

  size_t cur = 0;
  auto handler = [&](const uint8_t* msg, size_t len) {
    const uint64_t t_recv = __rdtsc();
    Stream& s = st[cur];
    MsgHeader h;
    std::memcpy(&h, msg, sizeof h);
    if (h.flags & kFlagEnd) {
      s.ended = true;
      ++ended;
      return;
    }
    if (h.seq != s.expect) {
      if (h.seq > s.expect) {
        s.lost += h.seq - s.expect;
        s.lost_i += h.seq - s.expect;
      } else {
        ++s.corrupt;
        ++s.corrupt_i;
      }
    }
    s.expect = h.seq + 1;
    const bool meas = h.seq >= warm_msgs;
    if (meas && s.warm) {
      if (s.msgs_i) flush_stream(cur, t_recv, nullptr);
      s.warm = false;
      if (!measuring) {
        measuring = true;
        ru0 = rusage_now();
        if (ctr.enabled) ctr.sample_all(cs0);
        t_meas0 = t_recv;
      }
    }
    const uint8_t* p = msg;
    if (copy) {
      std::memcpy(buf.get(), msg, len);
      p = buf.get();
    }
    if (len != P.msg_size || verify_payload(p, len, h.seq) != 0) {
      ++s.corrupt;
      ++s.corrupt_i;
      if (s.first_error.empty())
        s.first_error = "seq " + std::to_string(h.seq) + ": len " + std::to_string(len) + " or payload mismatch";
    }
    const uint64_t e2e = t_recv > h.t_sched ? C.ns(t_recv - h.t_sched) : 0;
    const uint64_t transit = t_recv > h.t_commit ? C.ns(t_recv - h.t_commit) : 0;
    s.e2e_i->record(e2e);
    s.transit_i->record(transit);
    ++s.msgs_i;
    s.bytes_i += len;
    if (meas) {
      s.e2e_r->record(e2e);
      s.transit_r->record(transit);
      ++s.rx_msgs;
      s.rx_bytes += len;
      if (!s.t_first) s.t_first = t_recv;
      s.t_last = t_recv;
      t_meas1 = t_recv;
    } else {
      ++s.warm_msgs_seen;
    }
  };

  while (ended < n) {
    bool any = false;
    for (cur = 0; cur < n; ++cur) {
      if (st[cur].ended) continue;
      const int got = subs[cur].poll(handler, P.poll_limit);
      if (got) any = true;
      else ++st[cur].empty_polls, ++st[cur].empty_i;
      if (subs[cur].failed()) fail("stream " + std::to_string(st[cur].writer) + ": " + subs[cur].error());
    }
    const uint64_t now = __rdtsc();
    if (any) last_progress = now;
    if (ended == n && !meas_closed) {
      meas_closed = true;
      ru1 = rusage_now();
      if (ctr.enabled) ctr.sample_all(cs1);
    }
    if (now >= next_tick) tick(now);
  }
  if (!meas_closed) {
    ru1 = rusage_now();
    if (ctr.enabled) ctr.sample_all(cs1);
  }
  if (!measuring) ru0 = ru1, cs0 = cs1;
  {
    CtrDelta cd = ser.counters();
    for (size_t i = 0; i < n; ++i)
      if (st[i].msgs_i || st[i].empty_i) flush_stream(i, __rdtsc(), i == 0 ? &cd : nullptr);
  }
  for (auto& s : subs) s.leave();

  const std::string base = P.out + "/r" + std::to_string(P.id);
  ser.write(base + ".ts.csv");
  J streams = J::arr();
  Hist e2e_all, transit_all;
  uint64_t rx = 0, rxb = 0, lost = 0, corrupt = 0, empty = 0;
  for (auto& s : st) {
    const std::string sb = base + ".s" + std::to_string(s.writer);
    s.e2e_r->write_csv(sb + ".hist_e2e.csv");
    s.transit_r->write_csv(sb + ".hist_transit.csv");
    e2e_all.add(*s.e2e_r);
    transit_all.add(*s.transit_r);
    J j = J::obj();
    j.set("stream", s.writer).set("rx_msgs", s.rx_msgs).set("rx_bytes", s.rx_bytes).set("lost", s.lost);
    j.set("corrupt", s.corrupt).set("empty_polls", s.empty_polls).set("warmup_msgs", s.warm_msgs_seen);
    j.set("measure_ns", s.t_last > s.t_first ? C.ns(s.t_last - s.t_first) : 0);
    j.set("first_error", s.first_error.empty() ? J() : J(s.first_error));
    j.set("e2e", hist_json(*s.e2e_r)).set("transit", hist_json(*s.transit_r));
    streams.push(j);
    rx += s.rx_msgs;
    rxb += s.rx_bytes;
    lost += s.lost;
    corrupt += s.corrupt;
    empty += s.empty_polls;
  }
  sum.set("streams", streams).set("rx_msgs", rx).set("rx_bytes", rxb).set("lost", lost).set("corrupt", corrupt);
  sum.set("empty_polls", empty).set("measure_ns", t_meas1 > t_meas0 ? C.ns(t_meas1 - t_meas0) : 0);
  sum.set("e2e", hist_json(e2e_all)).set("transit", hist_json(transit_all));
  sum.set("rusage_measure", rusage_json(ru1 - ru0)).set("counters_measure", counters_json(ctr, cs0, cs1));
}

// ------------------------------------------------------------------ shm adapters

struct ShmPub {
  ShmWriter w;
  template <class F> PubResult publish(F&& f, uint64_t& tc) { return w.publish(f, tc); }
  void flush() { w.flush(); }
  void tick(uint64_t now) { w.tick(now); }
  void drain(uint64_t) {}
  void idle() {}
  std::string error() const { return {}; }
};

struct ShmSub {
  Segment seg;
  ShmReader r;
  uint64_t next() const { return r.next(); }
  template <class H> int poll(H&& h, int limit) { return r.poll(h, limit); }
  void tick(uint64_t now) { r.heartbeat(now); }
  bool writer_alive(uint64_t now, uint64_t max_age) const { return now - r.writer_heartbeat() < max_age; }
  bool failed() const { return false; }
  std::string error() const { return {}; }
  void leave() { r.leave(); }
};

} // namespace

int run_ring(const ArgMap& args) {
  Params P = parse(args);
  if (P.cpu < 0) fail("ring workers refuse to run without --cpu");
  if (auto e = pin_to_cpu(P.cpu); !e.empty()) fail(e);
  if (P.role != "writer" && P.role != "reader") fail("--role must be writer or reader");
  if (!invariant_tsc()) skip("CPU lacks constant_tsc + nonstop_tsc: TSCs are not comparable across cores");
  if (P.msg_size < kHeader) skip("msg_size must be >= 32 (the header)");
  Fill fill;
  if (!parse_fill(P.fill, fill)) fail("unknown fill: " + P.fill);
  if (P.read_mode != "checksum" && P.read_mode != "copy") fail("read_mode must be checksum or copy");
  mkdir(P.out.c_str(), 0755);

  Clock C;
  C.hz = calibrate_tsc_hz_median();
  C.ns_per_tick = 1e9 / C.hz;
  const StampCost sc = stamp_overhead();
  Counters ctr;
  if (P.perf == "counters") ctr.open(parse_events(P.events));

  J sum = J::obj();
  sum.set("status", "ok").set("reason", J()).set("test", "ring").set("run_id", P.run_id);
  sum.set("role", P.role).set("id", P.id).set("medium", P.medium).set("tsc_hz", C.hz);
  sum.set("stamp_overhead_ns", J::obj().set("min", sc.min_ticks * C.ns_per_tick).set("median", sc.median_ticks * C.ns_per_tick));
  J ready = J::obj();
  ready.set("tsc_hz", C.hz).set("perf_counters", ctr.enabled ? 1 : 0);

  if (P.medium == "shm") {
    if (P.role == "writer") {
      Geometry g;
      if (auto e = geometry(P.rc, g); !e.empty()) skip(e);
      if (P.ring_path.empty()) fail("writer needs --ring_path");
      Segment seg;
      CreateInfo ci;
      if (auto e = create_segment(P.ring_path, P.rc, g, seg, ci); !e.empty()) fail(e);
      ShmPub pub;
      pub.w.attach(seg);
      pub.w.dead_ticks = C.ticks(double(P.dead_reader_ms) * 1e6);
      const uint64_t huge = smaps_huge_bytes(seg.base);
      J geo = J::obj();
      geo.set("slot_size", g.slot_size).set("slot_count", g.slot_count).set("window_slots", g.window_slots);
      geo.set("framing_bytes", g.framing_bytes).set("header_bytes", g.header_bytes).set("segment_bytes", g.segment_bytes);
      geo.set("buffer_bytes", g.slot_count * g.slot_size).set("window_bytes", g.window_slots * g.slot_size);
      geo.set("lines_per_msg", double(g.slot_size) / 64.0).set("page_bytes", g.page).set("huge_bytes", huge);
      geo.set("prefault_ns", C.ns(ci.prefault_ns_ticks)).set("populate_via", ci.populate_via);
      sum.set("ring", geo);
      ready.set("cpu", sched_getcpu());
      std::cout << "READY " << ready.dump() << std::endl;
      wait_start(C);
      writer_loop(pub, P, C, ctr, sum);
      sum.set("reader_died", pub.w.reader_died);
      unlink(P.ring_path.c_str());
      seg.unmap();
    } else {
      if (P.ring_paths.size() != P.streams.size() || P.streams.empty()) fail("reader needs --ring_paths and --streams of equal length");
      std::vector<ShmSub> subs(P.ring_paths.size());
      for (size_t i = 0; i < subs.size(); ++i) {
        if (auto e = open_segment(P.ring_paths[i], subs[i].seg); !e.empty()) fail(e);
        if (subs[i].seg.ctl->msg_size != P.msg_size) fail("ring msg_size differs from --msg_size");
        subs[i].r.cursor_every = P.cursor_every;
        const uint32_t cur = i < P.cursors.size() ? P.cursors[i] : P.cursor;
        if (auto e = subs[i].r.join(subs[i].seg, cur); !e.empty()) fail(e);
      }
      ready.set("cpu", sched_getcpu());
      std::cout << "READY " << ready.dump() << std::endl;
      wait_start(C);
      reader_loop(subs, P, C, ctr, sum);
      for (auto& s : subs) s.seg.unmap();
    }
  } else {
    std::string why;
    if (!run_medium(P.medium, P.role, P.mp, ready, sum, why,
                    [&](auto& pub) {
                      wait_start(C, [&] { pub.idle(); });
                      writer_loop(pub, P, C, ctr, sum);
                    },
                    [&](auto& subs) {
                      wait_start(C);
                      reader_loop(subs, P, C, ctr, sum);
                    },
                    P.id, P.streams, P.msg_size, P.cpu))
      (why.rfind("skip:", 0) == 0 ? skip(why.substr(5)) : fail(why));
  }
  ctr.finish();
  sum.set("cpu", sched_getcpu()).set("counters", events_json(ctr)).set("build", version_json());
  J params = J::obj();
  for (const auto& [k, v] : args) params.set(k, v);
  sum.set("args", params);
  std::cout << "DONE " << sum.dump() << std::endl;
  return 0;
}

} // namespace ct
