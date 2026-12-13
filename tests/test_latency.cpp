// Latency kind: the cycle visits every line once and returns to the start.
#undef NDEBUG
#include <cassert>
#include <cstdint>
#include <iostream>
#include <set>

#include "latency.hpp"

using latency::Line;

int main() {
  for (const char* pages : {"4k", "thp"}) {
    for (std::size_t n : {1u, 2u, 7u, 1000u, 65536u}) {
      latency::Buffer b;
      const std::string err = latency::alloc_lines(b, n, pages);
      assert(err.empty());
      Line* lines = b.lines;
      assert(reinterpret_cast<std::uintptr_t>(lines) % (2u << 20) == 0);
      latency::build_cycle(lines, n, 42);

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
      latency::free_lines(b);
    }
  }
  std::cout << "latency: all tests passed." << std::endl;
  return 0;
}
