// TSC calibration, rdtsc / rdtscp, CPU pinning.
#pragma once
#include <pthread.h>
#include <sched.h>
#include <time.h>
#include <x86intrin.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <utility>

namespace ct {

inline uint64_t tsc_start() { return __rdtsc(); }

inline uint64_t tsc_end() {
  unsigned aux;
  const uint64_t t = __rdtscp(&aux);
  _mm_lfence();
  return t;
}

inline uint64_t mono_raw_ns() {
  timespec ts;
  clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
  return uint64_t(ts.tv_sec) * 1000000000ull + uint64_t(ts.tv_nsec);
}

// TSC ticks per second, measured against CLOCK_MONOTONIC_RAW over ~100 ms.
inline double calibrate_tsc_hz() {
  double best = 0;
  for (int i = 0; i < 3; ++i) {
    const uint64_t n0 = mono_raw_ns();
    const uint64_t t0 = tsc_end();
    while (mono_raw_ns() - n0 < 33'000'000) {
    }
    const uint64_t n1 = mono_raw_ns();
    const uint64_t t1 = tsc_end();
    const double hz = double(t1 - t0) * 1e9 / double(n1 - n0);
    if (i == 0 || hz < best) best = hz; // smallest = least disturbed
  }
  return best;
}

// Pins the calling thread to one CPU. Empty string = ok.
inline std::string pin_to_cpu(int cpu) {
  cpu_set_t set;
  CPU_ZERO(&set);
  CPU_SET(cpu, &set);
  const int rc = pthread_setaffinity_np(pthread_self(), sizeof set, &set);
  if (rc != 0) return "pthread_setaffinity_np(" + std::to_string(cpu) + ") failed: " + std::to_string(rc);
  if (sched_getcpu() != cpu) sched_yield();
  return {};
}

} // namespace ct

namespace ct {

inline uint64_t realtime_ns() {
  timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  return uint64_t(ts.tv_sec) * 1000000000ull + uint64_t(ts.tv_nsec);
}

// Plan 004: median of `n` calibrations of `window_ms` each against CLOCK_MONOTONIC_RAW.
inline double calibrate_tsc_hz_median(int n = 5, int window_ms = 200) {
  double hz[16];
  if (n > 16) n = 16;
  for (int i = 0; i < n; ++i) {
    const uint64_t n0 = mono_raw_ns();
    const uint64_t t0 = tsc_end();
    while (mono_raw_ns() - n0 < uint64_t(window_ms) * 1000000ull) {
    }
    const uint64_t n1 = mono_raw_ns();
    const uint64_t t1 = tsc_end();
    hz[i] = double(t1 - t0) * 1e9 / double(n1 - n0);
  }
  for (int i = 1; i < n; ++i)
    for (int j = i; j > 0 && hz[j] < hz[j - 1]; --j) std::swap(hz[j], hz[j - 1]);
  return hz[n / 2];
}

// Cost of one rdtsc: min and median over `pairs` back-to-back pairs, in TSC ticks.
struct StampCost {
  double min_ticks = 0, median_ticks = 0;
};
inline StampCost stamp_overhead(int pairs = 1000000) {
  // a histogram of small tick deltas; anything >= 4096 is noise (interrupt)
  static uint32_t counts[4096];
  for (auto& c : counts) c = 0;
  uint64_t mn = ~0ull;
  int n = 0;
  for (int i = 0; i < pairs; ++i) {
    const uint64_t a = __rdtsc();
    const uint64_t b = __rdtsc();
    const uint64_t d = b - a;
    if (d < mn) mn = d;
    if (d < 4096) ++counts[d], ++n;
  }
  StampCost c;
  c.min_ticks = double(mn);
  int acc = 0;
  for (int d = 0; d < 4096; ++d) {
    acc += int(counts[d]);
    if (acc * 2 >= n) {
      c.median_ticks = d;
      break;
    }
  }
  return c;
}

// constant_tsc + nonstop_tsc from /proc/cpuinfo (needed to compare TSCs across cores).
inline bool invariant_tsc() {
  FILE* f = std::fopen("/proc/cpuinfo", "r");
  if (!f) return false;
  char line[8192];
  bool c = false, n = false;
  while (std::fgets(line, sizeof line, f)) {
    if (std::strncmp(line, "flags", 5) == 0) {
      c = std::strstr(line, " constant_tsc") != nullptr;
      n = std::strstr(line, " nonstop_tsc") != nullptr;
      break;
    }
  }
  std::fclose(f);
  return c && n;
}

} // namespace ct
