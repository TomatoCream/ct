#include <sys/mman.h>
#include <time.h>

#include <algorithm>
#include <cstdlib>
#include <new>
#include <numeric>
#include <random>
#include <vector>

#include "latency.hpp"

namespace latency {

namespace {

constexpr std::size_t kHugePage = 2u << 20;

double now_ns() {
  timespec ts{};
  clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
  return static_cast<double>(ts.tv_sec) * 1e9 + static_cast<double>(ts.tv_nsec);
}

}  // namespace

Line* alloc_lines(std::size_t n) {
  std::size_t bytes = n * sizeof(Line);
  bytes = (bytes + kHugePage - 1) / kHugePage * kHugePage;
  void* p = std::aligned_alloc(kHugePage, bytes);
  if (p == nullptr) throw std::bad_alloc();
  madvise(p, bytes, MADV_HUGEPAGE);  // best effort; ignore failure
  return static_cast<Line*>(p);
}

void free_lines(Line* lines) { std::free(lines); }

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

double measure_ns_per_hop(Line* lines, std::size_t n, std::size_t hops,
                          int reps) {
  Line* p = chase(lines, n);  // warmup: touch every line once
  double best = 1e300;
  for (int r = 0; r < reps; ++r) {
    double t0 = now_ns();
    p = chase(p, hops);
    double t1 = now_ns();
    best = std::min(best, (t1 - t0) / static_cast<double>(hops));
  }
  asm volatile("" : : "r"(p) : "memory");
  return best;
}

}  // namespace latency
