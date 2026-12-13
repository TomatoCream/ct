#include "latency.hpp"

#include <sys/mman.h>

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <numeric>
#include <random>
#include <vector>

#ifndef MAP_HUGE_2MB
#define MAP_HUGE_2MB (21 << 26)
#endif

namespace latency {

namespace {
constexpr std::size_t kHugePage = 2u << 20;
}  // namespace

std::string alloc_lines(Buffer& b, std::size_t n, const std::string& pages) {
  const std::size_t bytes = (n * sizeof(Line) + kHugePage - 1) / kHugePage * kHugePage;
  b = Buffer{};
  if (pages == "2m") {
    void* p = mmap(nullptr, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_HUGETLB | MAP_HUGE_2MB, -1, 0);
    if (p == MAP_FAILED) return std::string("mmap(MAP_HUGETLB): ") + strerror(errno) + " (2 MiB huge pages reserved/free?)";
    b.lines = static_cast<Line*>(p);
  } else if (pages == "4k" || pages == "thp") {
    // Over-map, then trim to a 2 MiB aligned range so THP can use PMD mappings.
    const std::size_t len = bytes + kHugePage;
    void* r = mmap(nullptr, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (r == MAP_FAILED) return std::string("mmap: ") + strerror(errno);
    auto* base = static_cast<char*>(r);
    char* a = reinterpret_cast<char*>((reinterpret_cast<std::uintptr_t>(base) + kHugePage - 1) & ~(kHugePage - 1));
    if (a > base) munmap(base, std::size_t(a - base));
    if (base + len > a + bytes) munmap(a + bytes, std::size_t(base + len - (a + bytes)));
    madvise(a, bytes, pages == "thp" ? MADV_HUGEPAGE : MADV_NOHUGEPAGE);
    b.lines = reinterpret_cast<Line*>(a);
  } else {
    return "unknown pages: " + pages + " (latency supports 4k, thp, 2m)";
  }
  b.n = n;
  b.mapped = bytes;
  return {};
}

void free_lines(Buffer& b) {
  if (b.lines) munmap(b.lines, b.mapped);
  b = Buffer{};
}

void build_cycle(Line* lines, std::size_t n, std::uint64_t seed) {
  std::vector<std::size_t> order(n);
  std::iota(order.begin(), order.end(), std::size_t{0});
  std::mt19937_64 rng(seed);
  std::shuffle(order.begin(), order.end(), rng);
  for (std::size_t i = 0; i < n; ++i) {
    lines[order[i]].next = &lines[order[(i + 1) % n]];
  }
}

__attribute__((noinline)) Line* chase(Line* p, std::size_t hops) {
  // Unrolled by 8; each load still depends on the previous one.
  std::size_t i = hops / 8;
  while (i-- > 0) {
    p = p->next; p = p->next; p = p->next; p = p->next;
    p = p->next; p = p->next; p = p->next; p = p->next;
  }
  for (std::size_t r = hops % 8; r > 0; --r) p = p->next;
  asm volatile("" : : "r"(p) : "memory");
  return p;
}

}  // namespace latency
