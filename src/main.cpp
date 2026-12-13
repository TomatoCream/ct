// Pointer-chasing latency sweep: L1 -> L2 -> L3 -> DRAM.
//
// Usage: main [max_MiB=512] [cpu=0]
// For stable numbers: sudo cpupower frequency-set -g performance

#include <sched.h>

#include <cstdio>
#include <cstdlib>
#include <vector>

#include "latency.hpp"

using latency::Line;

int main(int argc, char** argv) {
  std::size_t max_mib = argc > 1 ? std::strtoull(argv[1], nullptr, 10) : 512;
  int cpu = argc > 2 ? std::atoi(argv[2]) : 0;

  cpu_set_t set;
  CPU_ZERO(&set);
  CPU_SET(cpu, &set);
  if (sched_setaffinity(0, sizeof(set), &set) != 0) {
    std::perror("sched_setaffinity");
  }

  // 4 KiB .. max, steps of 1x, 1.5x per power of two.
  std::vector<std::size_t> sizes;
  for (std::size_t s = 4096; s <= max_mib << 20; s *= 2) {
    sizes.push_back(s);
    if (s * 3 / 2 <= max_mib << 20) sizes.push_back(s * 3 / 2);
  }

  constexpr std::size_t kHops = 1u << 23;
  constexpr int kReps = 3;

  std::printf("pinned to cpu %d, %zu hops x %d reps, 64 B lines\n\n", cpu,
              kHops, kReps);
  std::printf("%12s  %9s\n", "size", "ns/load");
  for (std::size_t bytes : sizes) {
    std::size_t n = bytes / sizeof(Line);
    Line* lines = latency::alloc_lines(n);
    latency::build_cycle(lines, n, 0x9e3779b97f4a7c15ull ^ n);
    double ns = latency::measure_ns_per_hop(lines, n, kHops, kReps);
    latency::free_lines(lines);

    char label[32];
    if (bytes >= (1u << 20)) {
      std::snprintf(label, sizeof label, "%.1f MiB", bytes / 1048576.0);
    } else {
      std::snprintf(label, sizeof label, "%.0f KiB", bytes / 1024.0);
    }
    int bar = static_cast<int>(ns * 0.6 + 0.5);
    std::printf("%12s  %9.2f  ", label, ns);
    for (int i = 0; i < bar && i < 80; ++i) std::putchar('#');
    std::putchar('\n');
    std::fflush(stdout);
  }
  return 0;
}
