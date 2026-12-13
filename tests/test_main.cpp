#undef NDEBUG
#include <cassert>
#include <cstdint>
#include <iostream>
#include <set>

#include "../src/latency.hpp"

using latency::Line;

int main() {
  for (std::size_t n : {1u, 2u, 7u, 1000u, 65536u}) {
    Line* lines = latency::alloc_lines(n);
    assert(reinterpret_cast<std::uintptr_t>(lines) % latency::kCacheLine == 0);
    latency::build_cycle(lines, n, 42);

    // Single cycle: n hops visit n distinct lines and return to start.
    std::set<Line*> seen;
    Line* p = lines;
    for (std::size_t i = 0; i < n; ++i) {
      assert(p >= lines && p < lines + n);
      seen.insert(p);
      p = p->next;
    }
    assert(p == lines);
    assert(seen.size() == n);
    assert(latency::chase(lines, n) == lines);
    assert(latency::chase(lines, 3 * n) == lines);

    latency::free_lines(lines);
  }
  std::cout << "All tests passed." << std::endl;
  return 0;
}
