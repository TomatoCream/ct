/* hostinv-probe: self-test numbers to tell whether two "identical" machines
 * really behave the same. One JSON line on stdout.
 *
 *   tsc_hz           TSC ticks over CLOCK_MONOTONIC_RAW, 200 ms, median of 5
 *   read_bw_gbps     sum of a 1 GiB buffer, median of 3
 *   dram_latency_ns  random pointer chase over 256 MiB, one pointer per 64 B line, 20 M loads
 *
 * Build: cc -O2 -o hostinv-probe hostinv-probe.c      Run: hostinv-probe --cpu 1
 */
#define _GNU_SOURCE
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

static double now_s(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC_RAW, &t);
  return t.tv_sec + t.tv_nsec * 1e-9;
}

static int cmp_d(const void *a, const void *b) {
  double x = *(const double *)a, y = *(const double *)b;
  return (x > y) - (x < y);
}

static double median(double *v, int n) {
  qsort(v, n, sizeof *v, cmp_d);
  return v[n / 2];
}

#if defined(__x86_64__)
static inline uint64_t tsc(void) {
  uint32_t lo, hi;
  __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi));
  return ((uint64_t)hi << 32) | lo;
}
#endif

static uint64_t rng = 0x9e3779b97f4a7c15ull;
static uint64_t next(void) { /* xorshift64* */
  rng ^= rng >> 12;
  rng ^= rng << 25;
  rng ^= rng >> 27;
  return rng * 0x2545f4914f6cdd1dull;
}

static void *big(size_t n) {
  void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (p == MAP_FAILED)
    return NULL;
  madvise(p, n, MADV_HUGEPAGE);
  return p;
}

int main(int argc, char **argv) {
  int cpu = -1;
  for (int i = 1; i + 1 < argc; i++)
    if (!strcmp(argv[i], "--cpu"))
      cpu = atoi(argv[i + 1]);
  if (cpu >= 0) {
    cpu_set_t s;
    CPU_ZERO(&s);
    CPU_SET(cpu, &s);
    if (sched_setaffinity(0, sizeof s, &s) != 0) {
      fprintf(stderr, "cannot pin to cpu %d\n", cpu);
      return 1;
    }
  }

  char tsc_json[64] = "{\"unavailable\": \"not x86\"}";
#if defined(__x86_64__)
  double hz[5];
  for (int r = 0; r < 5; r++) {
    double t0 = now_s();
    uint64_t c0 = tsc();
    while (now_s() - t0 < 0.2) {
    }
    uint64_t c1 = tsc();
    hz[r] = (c1 - c0) / (now_s() - t0);
  }
  snprintf(tsc_json, sizeof tsc_json, "%.0f", median(hz, 5));
#endif

  /* read bandwidth */
  size_t bw_n = (size_t)1 << 30;
  uint64_t *a = big(bw_n);
  if (!a) {
    fprintf(stderr, "mmap 1 GiB failed\n");
    return 1;
  }
  size_t words = bw_n / 8;
  for (size_t i = 0; i < words; i++)
    a[i] = i;
  double bw[3];
  volatile uint64_t sink = 0;
  for (int r = 0; r < 3; r++) {
    uint64_t s0 = 0, s1 = 0, s2 = 0, s3 = 0;
    double t0 = now_s();
    for (size_t i = 0; i < words; i += 4) {
      s0 += a[i];
      s1 += a[i + 1];
      s2 += a[i + 2];
      s3 += a[i + 3];
    }
    double t = now_s() - t0;
    sink += s0 + s1 + s2 + s3;
    bw[r] = bw_n / t / 1e9;
  }
  munmap(a, bw_n);

  /* DRAM latency: one random cycle over all lines (Sattolo) */
  size_t lat_n = (size_t)256 << 20, lines = lat_n / 64;
  char *buf = big(lat_n);
  if (!buf) {
    fprintf(stderr, "mmap 256 MiB failed\n");
    return 1;
  }
  uint32_t *perm = malloc(lines * sizeof *perm);
  for (size_t i = 0; i < lines; i++)
    perm[i] = (uint32_t)i;
  for (size_t i = lines - 1; i > 0; i--) {
    size_t j = next() % i;
    uint32_t t = perm[i];
    perm[i] = perm[j];
    perm[j] = t;
  }
  for (size_t i = 0; i < lines; i++)
    *(void **)(buf + (size_t)perm[i] * 64) = buf + (size_t)perm[(i + 1) % lines] * 64;
  free(perm);
  void **p = (void **)buf;
  for (size_t i = 0; i < lines; i++) /* warm the TLB / page tables */
    p = (void **)*p;
  const size_t loads = 20000000;
  double t0 = now_s();
  for (size_t i = 0; i < loads; i++)
    p = (void **)*p;
  double lat = (now_s() - t0) / loads * 1e9;
  sink += (uintptr_t)p;
  munmap(buf, lat_n);

  printf("{\"tsc_hz\": %s, \"read_bw_gbps\": %.2f, \"dram_latency_ns\": %.1f, \"sink\": %llu}\n", tsc_json,
         median(bw, 3), lat, (unsigned long long)(sink & 1));
  return 0;
}
