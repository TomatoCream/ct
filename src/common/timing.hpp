// TSC calibration, rdtsc / rdtscp, CPU pinning.
#pragma once
#include <pthread.h>
#include <sched.h>
#include <time.h>
#include <x86intrin.h>

#include <cstdint>
#include <string>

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
