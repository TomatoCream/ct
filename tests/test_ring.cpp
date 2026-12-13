// C++ tests for plan 004: histogram, MsgHeader, fill / verify, the shm ring.
//
// CT_RING_MSGS sets the two-thread message count (default 10M; the TSan build uses fewer).
#include <sys/wait.h>
#include <unistd.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include "hist.hpp"
#include "msg.hpp"
#include "shm_ring.hpp"

using namespace ct::ring;

static int failures = 0;
#define CHECK(cond, ...)                                        \
  do {                                                          \
    if (!(cond)) {                                              \
      ++failures;                                               \
      std::fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
      std::fprintf(stderr, __VA_ARGS__);                        \
      std::fputc('\n', stderr);                                 \
    }                                                           \
  } while (0)

static std::string seg_path(const char* tag) {
  static int n = 0;
  return "/dev/shm/ct-test-" + std::to_string(getpid()) + "-" + tag + "-" + std::to_string(n++);
}

// ------------------------------------------------------------------ histogram

static void test_hist() {
  // every value maps into a bucket that contains it; midpoint error < 1.6 %
  std::mt19937_64 rng(1);
  for (int i = 0; i < 200000; ++i) {
    const uint64_t v = 1 + (rng() >> (rng() % 60));
    const uint64_t vv = v > Hist::kMaxValue ? Hist::kMaxValue : v;
    const int b = Hist::index(vv);
    CHECK(Hist::low(b) <= vv && vv <= Hist::high(b), "value %llu not in bucket %d", (unsigned long long)vv, b);
    const double mid = 0.5 * double(Hist::low(b) + Hist::high(b));
    CHECK(std::fabs(mid - double(vv)) / double(vv) < 0.016, "error too large at %llu", (unsigned long long)vv);
  }
  CHECK(Hist::index(Hist::kMaxValue) == Hist::kBuckets - 1, "top bucket");
  CHECK(Hist::kMaxValue >= 60ull * 1000000000ull, "range must reach 60 s");
  // quantiles + merge
  Hist a, b, m;
  for (uint64_t v = 1; v <= 1000; ++v) a.record(v);
  for (uint64_t v = 1001; v <= 2000; ++v) b.record(v);
  m.add(a);
  m.add(b);
  CHECK(m.count() == 2000, "merged count");
  CHECK(std::fabs(m.quantile(0.5) - 1000) / 1000 < 0.016, "p50 = %f", m.quantile(0.5));
  CHECK(std::fabs(m.quantile(0.99) - 1980) / 1980 < 0.016, "p99 = %f", m.quantile(0.99));
  CHECK(m.min() == 1 && m.max() == 2000, "min/max");
  m.reset();
  CHECK(m.count() == 0 && m.quantile(0.5) == 0, "reset");
}

// ------------------------------------------------------------------ message

static void test_header() {
  MsgHeader h{0x0102030405060708ull, 0x1112131415161718ull, 0x2122232425262728ull, 0x31323334u, 0x4142, 0x5152};
  uint8_t b[32];
  std::memcpy(b, &h, 32);
  const uint8_t want[32] = {0x08, 0x07, 0x06, 0x05, 0x04, 0x03, 0x02, 0x01, 0x18, 0x17, 0x16, 0x15, 0x14, 0x13, 0x12, 0x11,
                            0x28, 0x27, 0x26, 0x25, 0x24, 0x23, 0x22, 0x21, 0x34, 0x33, 0x32, 0x31, 0x42, 0x41, 0x52, 0x51};
  CHECK(std::memcmp(b, want, 32) == 0, "header byte layout");
}

static void test_fill_verify() {
  for (Fill f : {Fill::Memset, Fill::Loop, Fill::RepStosb, Fill::Nt}) {
    for (size_t len : {32ul, 33ul, 64ul, 100ul, 4096ul, 65536ul}) {
      std::vector<uint8_t> raw(len + 128, 0xEE);
      uint8_t* m = reinterpret_cast<uint8_t*>((reinterpret_cast<uintptr_t>(raw.data()) + 63) & ~uintptr_t(63));
      std::memset(m + len, 0xEE, 64);
      fill_payload(m, len, pattern_byte(7), f);
      _mm_sfence();
      CHECK(verify_payload(m, len, 7) == 0, "fill %d len %zu verify", int(f), len);
      CHECK(m[len] == 0xEE, "fill %d len %zu wrote past the end", int(f), len);
      if (len > 40) {
        m[40] ^= 1;
        CHECK(verify_payload(m, len, 7) == 40, "corruption at 40 not found");
      }
    }
  }
}

// ------------------------------------------------------------------ ring

struct Ring {
  RingConfig c;
  Geometry g;
  Segment ws;
  CreateInfo ci;
  ShmWriter w;
  std::string path;
  bool ok = false;

  explicit Ring(RingConfig cfg, const char* tag = "r") : c(cfg) {
    path = seg_path(tag);
    if (auto e = geometry(c, g); !e.empty()) {
      CHECK(false, "geometry: %s", e.c_str());
      return;
    }
    if (auto e = create_segment(path, c, g, ws, ci); !e.empty()) {
      CHECK(false, "create: %s", e.c_str());
      return;
    }
    w.attach(ws);
    ok = true;
  }
  ~Ring() {
    ws.unmap();
    unlink(path.c_str());
  }
  PubResult pub(uint64_t seq, uint16_t flags = 0) {
    uint64_t tc;
    const uint32_t len = uint32_t(c.msg_size);
    return w.publish(
        [&](uint8_t* m) {
          fill_payload(m, len, pattern_byte(seq), c.nt ? Fill::Nt : Fill::Memset);
          write_header_body(m, 1, len, 3, flags);
        },
        tc);
  }
};

struct Reader {
  Segment s;
  ShmReader r;
  bool open(const std::string& path, uint32_t idx) {
    if (auto e = open_segment(path, s); !e.empty()) {
      CHECK(false, "open: %s", e.c_str());
      return false;
    }
    if (auto e = r.join(s, idx); !e.empty()) {
      CHECK(false, "join: %s", e.c_str());
      return false;
    }
    return true;
  }
  ~Reader() { s.unmap(); }
};

static const char* name(const RingConfig& c) {
  static char b[96];
  snprintf(b, sizeof b, "commit=%s framing=%s nt=%d msg=%zu align=%zu", c.commit == Commit::Batch ? "batch" : "slot",
           c.framing == Framing::Separate ? "separate" : "inline", int(c.nt), c.msg_size, c.slot_align);
  return b;
}

static std::vector<RingConfig> combos(size_t ring_bytes) {
  std::vector<RingConfig> out;
  for (Commit cm : {Commit::Slot, Commit::Batch})
    for (Framing fr : {Framing::Inline, Framing::Separate})
      for (bool nt : {false, true}) {
        RingConfig c;
        c.commit = cm;
        c.batch = cm == Commit::Batch ? 4 : 1;
        c.framing = fr;
        c.nt = nt;
        c.ring_bytes = ring_bytes;
        c.msg_size = 64;
        out.push_back(c);
      }
  return out;
}

static void test_geometry() {
  RingConfig c;
  Geometry g;
  CHECK(geometry(c, g).empty() && g.slot_size == 64 && g.slot_count == (size_t{128} << 20) / 64, "128 MiB / 64 B");
  c.framing = Framing::Separate;
  CHECK(geometry(c, g).empty() && g.slot_size == 128, "separate 64 B -> 128 B slot");
  c.framing = Framing::Inline;
  c.ring_bytes = size_t{96} << 20;
  c.msg_size = 192;
  CHECK(geometry(c, g).empty() && g.slot_count == (size_t{96} << 20) / 192, "non-power-of-two slot count");
  c.slot_align = 16;
  CHECK(!geometry(c, g).empty(), "inline + align 16 must be rejected");
  c.slot_align = 64;
  c.msg_size = 64;
  c.window = 4096;
  CHECK(geometry(c, g).empty() && g.window_slots == 64, "window 4 KiB = 64 slots");
  RingConfig d;
  d.pad_lines = 2;
  CHECK(geometry(d, g).empty() && g.line == 128 && g.header_bytes == 12288, "pad_lines 2 header = %zu", g.header_bytes);
  RingConfig e;
  CHECK(geometry(e, g).empty() && g.header_bytes == 8192,
        "pad_lines 1 header");
}

// single thread: order, wrap, full -> BackPressured, window
static void test_single_thread() {
  for (RingConfig c : combos(16 * 64)) { // 16 slots
    Ring R(c, "st");
    if (!R.ok) continue;
    Reader rd;
    if (!rd.open(R.path, 0)) continue;
    uint64_t expect = 0, pubs = 0;
    int bp = 0;
    for (int round = 0; round < 10; ++round) { // 10 laps of 16 slots + full checks
      while (R.pub(pubs) == PubResult::Ok) ++pubs;
      ++bp;
      R.w.flush();
      CHECK(pubs - expect == R.g.slot_count, "%s: ring holds %llu, want %llu", name(c), (unsigned long long)(pubs - expect),
            (unsigned long long)R.g.slot_count);
      int got = rd.r.poll(
          [&](const uint8_t* m, size_t len) {
            MsgHeader h;
            std::memcpy(&h, m, 32);
            CHECK(h.seq == expect, "%s: seq %llu want %llu", name(c), (unsigned long long)h.seq, (unsigned long long)expect);
            CHECK(len == 64 && verify_payload(m, len, h.seq) == 0, "%s: payload", name(c));
            ++expect;
          },
          1000);
      CHECK(uint64_t(got) == R.g.slot_count, "%s: polled %d", name(c), got);
    }
    CHECK(expect == 10 * R.g.slot_count && bp == 10, "%s: laps", name(c));
  }
  // window
  RingConfig c;
  c.ring_bytes = 64 * 64;
  c.window = 8 * 64;
  Ring R(c, "win");
  Reader rd;
  if (R.ok && rd.open(R.path, 0)) {
    int n = 0;
    while (R.pub(uint64_t(n)) == PubResult::Ok) ++n;
    CHECK(n == 8, "window 8 slots: published %d", n);
  }
  // no reader active -> never back-pressured
  RingConfig c2;
  c2.ring_bytes = 8 * 64;
  Ring R2(c2, "nor");
  if (R2.ok) {
    int n = 0;
    for (; n < 100; ++n)
      if (R2.pub(uint64_t(n)) != PubResult::Ok) break;
    CHECK(n == 100, "no active reader must not block (got %d)", n);
  }
}

// two threads: no loss, no corruption, in order
static void test_two_threads(uint64_t msgs) {
  std::vector<RingConfig> cs = combos(size_t{1} << 20);
  RingConfig big;
  big.msg_size = 1000; // not a multiple of the line
  big.slot_align = 128;
  big.ring_bytes = size_t{1} << 20;
  cs.push_back(big);
  bool first = true;
  for (RingConfig c : cs) {
    const uint64_t n = first ? msgs : msgs / 10;
    first = false;
    Ring R(c, "tt");
    if (!R.ok) continue;
    Reader rd;
    if (!rd.open(R.path, 0)) continue;
    uint64_t bad = 0, lost = 0, got = 0;
    std::thread t([&] {
      uint64_t expect = 0;
      while (expect < n + 1) {
        rd.r.poll(
            [&](const uint8_t* m, size_t len) {
              MsgHeader h;
              std::memcpy(&h, m, 32);
              if (h.flags & kFlagEnd) {
                expect = n + 1;
                return;
              }
              if (h.seq != expect) ++lost;
              if (len != c.msg_size || verify_payload(m, len, h.seq) != 0) ++bad;
              expect = h.seq + 1;
              ++got;
            },
            64);
      }
      rd.r.leave();
    });
    for (uint64_t s = 0; s < n; ++s)
      while (R.pub(s) != PubResult::Ok) {
      }
    while (R.pub(n, kFlagEnd) != PubResult::Ok) {
    }
    R.w.flush();
    t.join();
    CHECK(got == n && lost == 0 && bad == 0, "%s: got %llu of %llu, lost %llu, corrupt %llu", name(c),
          (unsigned long long)got, (unsigned long long)n, (unsigned long long)lost, (unsigned long long)bad);
  }
}

// a torn / hostile len in the slot never makes the reader hand over more than msg_size
static void test_torn_len() {
  for (Framing fr : {Framing::Inline, Framing::Separate}) {
    RingConfig c;
    c.framing = fr;
    c.ring_bytes = 16 * 128;
    Ring R(c, "torn");
    Reader rd;
    if (!R.ok || !rd.open(R.path, 0)) continue;
    uint64_t tc;
    R.w.publish(
        [&](uint8_t* m) {
          fill_payload(m, 64, 0, Fill::Memset);
          write_header_body(m, 1, 0xFFFFFFF0u, 0, 0); // hostile len
        },
        tc);
    size_t seen = 0;
    rd.r.poll([&](const uint8_t*, size_t len) { seen = len; }, 1);
    CHECK(seen == 64, "framing %d: torn len handed over as %zu", int(fr), seen);
  }
}

// dead reader (cursor active, pid gone) unblocks the writer after dead_ticks
static void test_dead_reader() {
  RingConfig c;
  c.ring_bytes = 8 * 64;
  c.readers = 2;
  Ring R(c, "dead");
  if (!R.ok) return;
  Reader alive;
  alive.open(R.path, 0);
  const pid_t child = fork();
  if (child == 0) {
    Segment s;
    ShmReader r;
    if (!open_segment(R.path, s).empty() || !r.join(s, 1).empty()) _exit(1);
    _exit(0); // dies with active = 1
  }
  int st = 0;
  waitpid(child, &st, 0);
  CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "child join");
  R.w.dead_ticks = 1000000; // ~0.3 ms
  int n = 0;
  while (R.pub(uint64_t(n)) == PubResult::Ok) ++n;
  CHECK(n == 8, "fills the ring first (%d)", n);
  // the live reader consumes; the dead one holds the writer back until detected
  alive.r.poll([](const uint8_t*, size_t) {}, 100);
  const uint64_t t0 = __rdtsc();
  PubResult r = PubResult::BackPressured;
  while ((r = R.pub(uint64_t(n))) != PubResult::Ok && __rdtsc() - t0 < 20000000000ull) {
  }
  CHECK(r == PubResult::Ok && R.w.reader_died, "dead reader did not unblock the writer");
  CHECK(load_acq(&R.ws.cursor(1)->active) == 0, "dead cursor still active");
}

// a reader joining late starts at the current write position
static void test_late_joiner() {
  RingConfig c;
  c.ring_bytes = 64 * 64;
  Ring R(c, "late");
  if (!R.ok) return;
  Reader first;
  first.open(R.path, 0);
  for (uint64_t s = 0; s < 10; ++s) R.pub(s);
  first.r.poll([](const uint8_t*, size_t) {}, 100);
  R.w.tick(__rdtsc()); // slot commit: write_seq is advisory, stored on ticks
  Reader late;
  late.open(R.path, 1);
  CHECK(late.r.next() == 10, "late joiner starts at %llu, want 10", (unsigned long long)late.r.next());
  R.pub(10);
  uint64_t seen = ~0ull;
  late.r.poll(
      [&](const uint8_t* m, size_t) {
        MsgHeader h;
        std::memcpy(&h, m, 32);
        seen = h.seq;
      },
      10);
  CHECK(seen == 10, "late joiner got seq %llu", (unsigned long long)seen);
}

// cursor_every > 1 must not deadlock: an idle poll stores the cursor
static void test_cursor_every() {
  RingConfig c;
  c.ring_bytes = 8 * 64;
  Ring R(c, "ce");
  Reader rd;
  if (!R.ok || !rd.open(R.path, 0)) return;
  rd.r.cursor_every = 64;
  uint64_t s = 0;
  for (int round = 0; round < 5; ++round) {
    while (R.pub(s) == PubResult::Ok) ++s;
    while (rd.r.poll([](const uint8_t*, size_t) {}, 100) > 0) {
    }
  }
  CHECK(s == 40, "cursor_every 64 on an 8-slot ring: published %llu", (unsigned long long)s);
}

int main() {
  const char* env = std::getenv("CT_RING_MSGS");
  const uint64_t msgs = env ? std::strtoull(env, nullptr, 10) : 10000000ull;
  test_hist();
  test_header();
  test_fill_verify();
  test_geometry();
  test_single_thread();
  test_torn_len();
  test_late_joiner();
  test_cursor_every();
  test_dead_reader();
  test_two_threads(msgs);
  if (failures) {
    std::fprintf(stderr, "%d failure(s)\n", failures);
    return 1;
  }
  std::printf("ring: all tests passed (%llu messages two-thread)\n", (unsigned long long)msgs);
  return 0;
}
