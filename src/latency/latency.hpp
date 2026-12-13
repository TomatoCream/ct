// Pointer chasing: one random cycle through a buffer of 64 B lines.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace latency {

inline constexpr std::size_t kCacheLine = 64;

// One node per cache line, so no two hops ever share a line.
struct alignas(kCacheLine) Line {
  Line* next;
  char pad[kCacheLine - sizeof(Line*)];
};
static_assert(sizeof(Line) == kCacheLine);

struct Buffer {
  Line* lines = nullptr;
  std::size_t n = 0;       // lines in the cycle
  std::size_t mapped = 0;  // bytes mapped (rounded up to the page size)
};

// Maps n lines, 2 MiB aligned. pages: "thp" (madvise MADV_HUGEPAGE, the
// default), "4k" (MADV_NOHUGEPAGE), "2m" (MAP_HUGETLB). Returns an empty
// string on success, else the reason (a missing huge page is a skip).
std::string alloc_lines(Buffer& b, std::size_t n, const std::string& pages = "thp");
void free_lines(Buffer& b);

// Links the lines into one random cycle that visits every line once.
void build_cycle(Line* lines, std::size_t n, std::uint64_t seed);

// Follows `hops` pointers from `start` and returns where it ended.
Line* chase(Line* start, std::size_t hops);

}  // namespace latency
