// C++ tests: every method x msg_size writes exactly msg_size bytes per message,
// nothing in the gaps or past the region end; verify passes; header layout.
#include <sys/mman.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "message.hpp"
#include "methods.hpp"
#include "region.hpp"

using namespace wb;

static int failures = 0;
#define CHECK(cond, ...)                                    \
  do {                                                      \
    if (!(cond)) {                                          \
      ++failures;                                           \
      std::fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
      std::fprintf(stderr, __VA_ARGS__);                    \
      std::fputc('\n', stderr);                             \
    }                                                       \
  } while (0)

static constexpr uint8_t kCanary = 0xEE;

static void test_header_layout() {
  MsgHeader h{0x0102030405060708ull, 0x1112131415161718ull, 0x21222324u, 0x31323334u, 0x4142434445464748ull};
  uint8_t b[32];
  std::memcpy(b, &h, 32);
  const uint8_t want[32] = {0x08, 0x07, 0x06, 0x05, 0x04, 0x03, 0x02, 0x01, 0x18, 0x17, 0x16,
                            0x15, 0x14, 0x13, 0x12, 0x11, 0x24, 0x23, 0x22, 0x21, 0x34, 0x33,
                            0x32, 0x31, 0x48, 0x47, 0x46, 0x45, 0x44, 0x43, 0x42, 0x41};
  CHECK(std::memcmp(b, want, 32) == 0, "header byte layout is not little-endian seq/t_write/len/flags/reserved");
}

static void test_layout() {
  Layout L;
  CHECK(make_layout(size_t{1} << 30, 64, 64, L).empty(), "1 GiB / 64");
  CHECK(L.msgs_per_pass == 16777216, "msgs_per_pass = %zu", L.msgs_per_pass);
  CHECK(L.msgs_per_block == 16384, "msgs_per_block = %zu", L.msgs_per_block);
  CHECK(!make_layout(1 << 20, 48, 64, L).empty(), "msg_size 48 must be rejected");
  CHECK(!make_layout(1 << 20, 64, 32, L).empty(), "align 32 must be rejected");
  CHECK(make_layout(1 << 20, 64, 128, L).empty() && L.stride == 128, "stride rounds up to align");
}

static void test_verify_detects() {
  alignas(64) uint8_t m[128];
  BlockCtx c{};
  c.base = m;
  c.stride = 128;
  c.msg_size = 128;
  c.n = 1;
  c.seq0 = 0;
  c.t_write = 7;
  wbench_block_memset(&c);
  CHECK(verify_msg(m, 0, 128).empty(), "fresh message verifies");
  m[100] ^= 1;
  CHECK(!verify_msg(m, 0, 128).empty(), "corrupt payload detected");
  m[100] ^= 1;
  m[0] ^= 1;
  CHECK(!verify_msg(m, 0, 128).empty(), "corrupt seq detected");
}

// Runs one method over a region with gaps between messages (align = 2 x msg_size)
// and a tail shorter than one stride; checks every byte.
static void test_method(const MethodInfo& m, size_t msg_size, bool per_msg_fence) {
  const size_t align = 2 * msg_size;
  const size_t stride = align;
  const size_t region = 5 * stride + msg_size / 2 + 64; // 5 messages + a tail
  const size_t page = 4096;
  const size_t map_len = (region + page - 1) / page * page;

  int fd = -1;
  uint8_t* p;
  if (m.needs_fd) {
    fd = memfd_create("wbench-test", MFD_CLOEXEC);
    CHECK(fd >= 0 && ftruncate(fd, off_t(map_len)) == 0, "memfd");
    p = static_cast<uint8_t*>(mmap(nullptr, map_len + page, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0));
    mmap(p, map_len, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, fd, 0);
  } else {
    // region + one PROT_NONE guard page right after the mapping
    p = static_cast<uint8_t*>(mmap(nullptr, map_len + page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0));
    mprotect(p + map_len, page, PROT_NONE);
  }
  std::memset(p, kCanary, map_len);

  Layout L;
  const std::string le = make_layout(region, msg_size, align, L);
  CHECK(le.empty(), "layout: %s", le.c_str());
  CHECK(L.msgs_per_pass == 5, "msgs_per_pass %zu", L.msgs_per_pass);

  void* stage = aligned_alloc(64, msg_size);
  BlockCtx c{};
  c.base = p;
  c.stride = L.stride;
  c.msg_size = msg_size;
  c.stage = static_cast<uint8_t*>(stage);
  c.fd = fd;
  c.fence_per_msg = per_msg_fence;
  c.t_write = 12345;
  // two blocks: [0,2) and [2,5)
  c.seq0 = 0;
  c.n = 2;
  m.fn(&c);
  c.seq0 = 2;
  c.n = 3;
  m.fn(&c);
  _mm_sfence();
  CHECK(c.err == 0, "%s: err %d", std::string(m.name).c_str(), c.err);
  if (m.needs_fd) CHECK(c.syscalls == 5, "pwrite self-count %lu", (unsigned long)c.syscalls);

  const std::string nm(m.name);
  for (size_t i = 0; i < L.msgs_per_pass; ++i) {
    const uint8_t* q = p + i * L.stride;
    const std::string e = verify_msg(q, i, msg_size);
    CHECK(e.empty(), "%s msg_size %zu msg %zu: %s", nm.c_str(), msg_size, i, e.c_str());
    bool gap_ok = true;
    for (size_t j = msg_size; j < L.stride; ++j) gap_ok &= q[j] == kCanary;
    CHECK(gap_ok, "%s msg_size %zu: wrote past message %zu", nm.c_str(), msg_size, i);
  }
  bool tail_ok = true;
  for (size_t j = L.msgs_per_pass * L.stride; j < map_len; ++j) tail_ok &= p[j] == kCanary;
  CHECK(tail_ok, "%s msg_size %zu: wrote past the last message", nm.c_str(), msg_size);

  free(stage);
  munmap(p, map_len + page);
  if (fd >= 0) close(fd);
}

static void test_regions() {
  // shm_open + 4k + populate: create, write a byte, destroy, nothing left behind.
  RegionSpec s;
  s.size = 8 << 20;
  Region r;
  Result res = create_region(s, r);
  CHECK(res.outcome == Outcome::Ok, "create shm_open: %s", res.reason.c_str());
  if (res.outcome == Outcome::Ok) {
    res = prefault_region(s, r);
    CHECK(res.outcome == Outcome::Ok, "prefault: %s", res.reason.c_str());
    r.p[0] = 1;
    destroy_region(r);
  }
  CHECK(leftovers(s).empty(), "leftovers after destroy");
  // impossible combinations are skips, not failures
  RegionSpec bad = s;
  bad.pages = "2m";
  Region r2;
  CHECK(create_region(bad, r2).outcome == Outcome::Skip, "shm_open + 2m must skip");
  bad = s;
  bad.create = "anon_shared";
  bad.want_fd = true;
  Region r3;
  CHECK(create_region(bad, r3).outcome == Outcome::Skip, "pwrite + anon_shared must skip");
}

int main() {
  test_header_layout();
  test_layout();
  test_verify_detects();
  int ran = 0;
  for (const auto& m : kMethods) {
    if (!m.fn) {
      std::printf("skip %s: not compiled in\n", std::string(m.name).c_str());
      continue;
    }
    if ((m.needs == "avx512" && !__builtin_cpu_supports("avx512f")) || (m.needs == "avx2" && !__builtin_cpu_supports("avx2")))
      continue;
    for (size_t sz = 64; sz <= 65536; sz *= 2) {
      test_method(m, sz, false);
      if (m.nt) test_method(m, sz, true);
      ++ran;
    }
  }
  test_regions();
  std::printf("%d method x size cases, %d failures\n", ran, failures);
  return failures ? 1 : 0;
}
