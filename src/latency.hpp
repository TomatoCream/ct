#pragma once

#include <cstddef>
#include <cstdint>

namespace latency {

inline constexpr std::size_t kCacheLine = 64;

// One node per cache line, so no two hops ever share a line.
struct alignas(kCacheLine) Line {
  Line* next;
  char pad[kCacheLine - sizeof(Line*)];
};
static_assert(sizeof(Line) == kCacheLine);

// Allocates n lines, 2 MiB aligned and advised for transparent huge pages
// to keep TLB misses out of the measurement.
Line* alloc_lines(std::size_t n);
void free_lines(Line* lines);

// Links the lines into one random cycle that visits every line once.
void build_cycle(Line* lines, std::size_t n, std::uint64_t seed);

// Follows `hops` pointers from `start` and returns where it ended.
Line* chase(Line* start, std::size_t hops);

// Average nanoseconds per dependent load, best of `reps` timed runs,
// after one warmup traversal of all n lines.
double measure_ns_per_hop(Line* lines, std::size_t n, std::size_t hops,
                          int reps);

}  // namespace latency
