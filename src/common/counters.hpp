// perf_event_open counters (read with rdpmc, no syscall), rusage, /proc readers.
#pragma once
#include <linux/perf_event.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <x86intrin.h>

#include <cerrno>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "proc.hpp" // read_file, errstr

namespace ct {

// Fixed slots: every block row and pass total has one value per slot.
// Slots from kPageFaults on are kernel-side counts (software events, tracepoints), read with read().
enum Slot : int {
  kCycles, kInstructions, kRefCycles, kLlcMiss, kDtlbMiss, kPageFaults, kCtxSwitches, kMigrations, kSyscalls, kSlots
};
inline constexpr const char* kSlotNames[kSlots] = {"cycles",      "instructions",     "ref_cycles",
                                                   "llc_miss",    "dtlb_miss",        "page_faults",
                                                   "context_switches", "cpu_migrations", "syscalls"};

// Kernel-side events: no PMC, so no rdpmc; read() them.
inline bool kernel_side(uint32_t type) { return type == PERF_TYPE_SOFTWARE || type == PERF_TYPE_TRACEPOINT; }

// raw_syscalls:sys_enter tracepoint id from tracefs, or ~0 when tracefs is not readable.
inline uint64_t syscall_tracepoint_id() {
  for (const char* p : {"/sys/kernel/tracing/events/raw_syscalls/sys_enter/id",
                        "/sys/kernel/debug/tracing/events/raw_syscalls/sys_enter/id"}) {
    std::ifstream f(p);
    uint64_t id = 0;
    if (f >> id) return id;
  }
  return ~uint64_t{0};
}

struct EventSpec {
  int slot;
  std::string name; // perf name, for the record
  uint32_t type;
  uint64_t config;
};

inline std::vector<EventSpec> default_events() {
  auto hc = [](uint64_t id, uint64_t op, uint64_t res) { return id | (op << 8) | (res << 16); };
  return {
      {kCycles, "cycles", PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES},
      {kInstructions, "instructions", PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS},
      {kRefCycles, "ref-cycles", PERF_TYPE_HARDWARE, PERF_COUNT_HW_REF_CPU_CYCLES},
      {kLlcMiss, "LLC-load-misses", PERF_TYPE_HW_CACHE,
       hc(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},
      {kLlcMiss, "LLC-store-misses", PERF_TYPE_HW_CACHE,
       hc(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_MISS)},
      {kDtlbMiss, "dTLB-load-misses", PERF_TYPE_HW_CACHE,
       hc(PERF_COUNT_HW_CACHE_DTLB, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},
      {kDtlbMiss, "dTLB-store-misses", PERF_TYPE_HW_CACHE,
       hc(PERF_COUNT_HW_CACHE_DTLB, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_MISS)},
      {kPageFaults, "page-faults", PERF_TYPE_SOFTWARE, PERF_COUNT_SW_PAGE_FAULTS},
      {kCtxSwitches, "context-switches", PERF_TYPE_SOFTWARE, PERF_COUNT_SW_CONTEXT_SWITCHES},
      {kMigrations, "cpu-migrations", PERF_TYPE_SOFTWARE, PERF_COUNT_SW_CPU_MIGRATIONS},
      // every syscall the thread makes (counted in the kernel: exclude_kernel off for it)
      {kSyscalls, "raw_syscalls:sys_enter", PERF_TYPE_TRACEPOINT, syscall_tracepoint_id()},
  };
}

struct Counter {
  EventSpec spec;
  int fd = -1;
  perf_event_mmap_page* pg = nullptr;
  bool rdpmc_used = false;
  bool read_fallback = false;
  std::string error;
  bool multiplexed = false;
};

struct Sample {
  uint64_t v[kSlots] = {};
  bool have[kSlots] = {};
};

class Counters {
 public:
  bool enabled = false;
  std::vector<Counter> ctrs;

  // `overrides` replaces every default event of the slots it names.
  void open(const std::vector<EventSpec>& overrides) {
    enabled = true;
    std::vector<EventSpec> evs;
    bool overridden[kSlots] = {};
    for (const auto& o : overrides) overridden[o.slot] = true;
    for (const auto& e : default_events())
      if (!overridden[e.slot]) evs.push_back(e);
    for (const auto& o : overrides) evs.push_back(o);
    for (const auto& e : evs) {
      Counter c;
      c.spec = e;
      perf_event_attr a{};
      a.size = sizeof a;
      a.type = e.type;
      a.config = e.config;
      a.exclude_kernel = e.type == PERF_TYPE_TRACEPOINT ? 0 : 1;
      a.exclude_hv = 1;
      a.read_format = PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
      c.fd = e.type == PERF_TYPE_TRACEPOINT && e.config == ~uint64_t{0}
                 ? (errno = EACCES, -1) // tracefs not readable
                 : int(syscall(SYS_perf_event_open, &a, 0, -1, -1, 0));
      if (c.fd < 0) {
        c.error = errstr(errno);
      } else if (!kernel_side(e.type)) {
        void* m = mmap(nullptr, size_t(sysconf(_SC_PAGESIZE)), PROT_READ, MAP_SHARED, c.fd, 0);
        if (m != MAP_FAILED) c.pg = static_cast<perf_event_mmap_page*>(m);
      }
      ctrs.push_back(std::move(c));
    }
  }

  // Hardware counters only, via rdpmc (falls back to read() when the event is
  // not currently on a PMC). Called at every block boundary.
  void sample_hw(Sample& s) {
    for (int i = 0; i < kSlots; ++i) s.have[i] = false, s.v[i] = 0;
    for (auto& c : ctrs) {
      if (c.fd < 0 || kernel_side(c.spec.type)) continue;
      s.v[c.spec.slot] += read_one(c);
      s.have[c.spec.slot] = true;
    }
  }

  // Software counters via read(): page faults, context switches, migrations.
  void sample_sw(Sample& s) {
    for (auto& c : ctrs) {
      if (c.fd < 0 || !kernel_side(c.spec.type)) continue;
      s.v[c.spec.slot] += read_syscall(c);
      s.have[c.spec.slot] = true;
    }
  }

  void sample_all(Sample& s) {
    sample_hw(s);
    sample_sw(s);
  }

  // Checks multiplexing once at the end (time_running < time_enabled).
  void finish() {
    for (auto& c : ctrs) {
      if (c.fd < 0) continue;
      uint64_t buf[3] = {};
      if (::read(c.fd, buf, sizeof buf) == ssize_t(sizeof buf)) c.multiplexed = buf[2] < buf[1];
    }
  }

  ~Counters() {
    for (auto& c : ctrs) {
      if (c.pg) munmap(c.pg, size_t(sysconf(_SC_PAGESIZE)));
      if (c.fd >= 0) close(c.fd);
    }
  }

 private:
  static uint64_t read_syscall(Counter& c) {
    uint64_t buf[3] = {};
    if (::read(c.fd, buf, sizeof buf) != ssize_t(sizeof buf)) return 0;
    return buf[0];
  }

  static uint64_t read_one(Counter& c) {
    if (c.pg) {
      perf_event_mmap_page* pc = c.pg;
      uint32_t seq;
      uint64_t count;
      bool ok;
      do {
        seq = pc->lock;
        __atomic_signal_fence(__ATOMIC_ACQUIRE);
        const uint32_t idx = pc->index;
        count = uint64_t(pc->offset);
        ok = pc->cap_user_rdpmc && idx;
        if (ok) {
          const uint16_t w = pc->pmc_width;
          int64_t pmc = int64_t(__rdpmc(int(idx - 1)));
          pmc <<= 64 - w;
          pmc >>= 64 - w;
          count += uint64_t(pmc);
        }
        __atomic_signal_fence(__ATOMIC_RELEASE);
      } while (pc->lock != seq);
      if (ok) {
        c.rdpmc_used = true;
        return count;
      }
    }
    c.read_fallback = true;
    return read_syscall(c);
  }
};

// ------------------------------------------------------------------ /proc etc.

struct Rusage {
  int64_t minflt = 0, majflt = 0, nvcsw = 0, nivcsw = 0;
};

inline Rusage rusage_now() {
  rusage u{};
  getrusage(RUSAGE_THREAD, &u);
  return {u.ru_minflt, u.ru_majflt, u.ru_nvcsw, u.ru_nivcsw};
}

inline Rusage operator-(const Rusage& a, const Rusage& b) {
  return {a.minflt - b.minflt, a.majflt - b.majflt, a.nvcsw - b.nvcsw, a.nivcsw - b.nivcsw};
}

// "Key: 123 kB" or "key 123" files -> map (values in the file's own unit).
inline std::map<std::string, int64_t> read_kv(const std::string& path, const std::vector<std::string>& keys) {
  std::map<std::string, int64_t> out;
  std::istringstream in(read_file(path));
  std::string line;
  while (std::getline(in, line)) {
    std::string k;
    std::istringstream ls(line);
    ls >> k;
    if (!k.empty() && k.back() == ':') k.pop_back();
    for (const auto& want : keys)
      if (k == want) {
        int64_t v = 0;
        ls >> v;
        out[k] = v;
      }
  }
  return out;
}

inline const std::vector<std::string> kVmstatKeys = {"pgfault", "thp_fault_alloc", "thp_fault_fallback", "thp_file_alloc",
                                                     "thp_file_mapped"};
inline const std::vector<std::string> kSmapsKeys = {"Rss", "Shmem", "ShmemPmdMapped", "AnonHugePages", "FilePmdMapped",
                                                    "Shared_Hugetlb", "Private_Hugetlb"};
inline const std::vector<std::string> kStatusKeys = {"HugetlbPages", "VmLck", "VmRSS"};

inline std::map<std::string, int64_t> vmstat_now() { return read_kv("/proc/vmstat", kVmstatKeys); }
inline std::map<std::string, int64_t> smaps_rollup_now() { return read_kv("/proc/self/smaps_rollup", kSmapsKeys); }
inline std::map<std::string, int64_t> status_now() { return read_kv("/proc/self/status", kStatusKeys); }

inline std::map<std::string, int64_t> diff(const std::map<std::string, int64_t>& a, const std::map<std::string, int64_t>& b) {
  std::map<std::string, int64_t> out;
  for (const auto& [k, v] : a) {
    auto it = b.find(k);
    out[k] = v - (it == b.end() ? 0 : it->second);
  }
  return out;
}

} // namespace ct
