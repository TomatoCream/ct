// Region create / pages / prefault / destroy, and smaps verification.
#pragma once
#include <dirent.h>
#include <fcntl.h>
#include <linux/memfd.h>
#include <sys/ipc.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/shm.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cerrno>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#ifndef MADV_POPULATE_WRITE
#define MADV_POPULATE_WRITE 23
#endif
#ifndef MFD_HUGE_2MB
#define MFD_HUGE_2MB (21U << 26)
#define MFD_HUGE_1GB (30U << 26)
#endif
#ifndef SHM_HUGE_2MB
#define SHM_HUGE_2MB (21U << 26)
#endif

namespace wb {

struct RegionSpec {
  std::string create = "shm_open"; // shm_open | memfd | sysv | anon_shared | hugetlbfs
  std::string pages = "4k";        // 4k | thp | 2m | 1g
  std::string prefault = "populate"; // none | populate | madvise | touch | mlock
  size_t size = 0;
  std::string hugetlbfs_2m = "auto";
  std::string hugetlbfs_1g = "auto";
  bool want_fd = false; // pwrite needs a file descriptor
};

enum class Outcome { Ok, Skip, Fail };

struct Region {
  uint8_t* p = nullptr;
  size_t size = 0;
  size_t map_len = 0;
  int fd = -1;
  int shmid = -1;
  std::string shm_name;      // shm_open name (unlinked right after mmap)
  std::string file_path;     // hugetlbfs file (unlinked right after mmap)
  size_t page_size = 4096;   // backing page size requested
  std::string populate_via;  // how prefault was done
  std::vector<std::string> notes;
  uint64_t setup_syscalls = 0; // self-count of create + prefault syscalls
  uint64_t create_ns = 0;
  uint64_t prefault_ns = 0;
};

struct Result {
  Outcome outcome = Outcome::Ok;
  std::string reason;
  static Result ok() { return {}; }
  static Result skip(std::string r) { return {Outcome::Skip, std::move(r)}; }
  static Result fail(std::string r) { return {Outcome::Fail, std::move(r)}; }
};

inline std::string errstr(int e) { return std::string(strerrordesc_np(e)) + " (" + strerrorname_np(e) + ")"; }

inline std::string read_file(const std::string& path) {
  std::ifstream f(path);
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

// Finds a hugetlbfs mount with the given pagesize option the user can write.
inline std::string find_hugetlbfs(const std::string& want, size_t page) {
  if (want != "auto" && !want.empty()) return want;
  const std::string ps = page == (size_t{1} << 30) ? "pagesize=1024M" : "pagesize=2M";
  std::istringstream in(read_file("/proc/mounts"));
  std::string dev, dir, type, opts, rest;
  while (in >> dev >> dir >> type >> opts) {
    std::getline(in, rest);
    if (type != "hugetlbfs") continue;
    const bool match = opts.find(ps) != std::string::npos ||
                       (page == (size_t{1} << 30) && opts.find("pagesize=1G") != std::string::npos) ||
                       (page != (size_t{1} << 30) && opts.find("pagesize=") == std::string::npos);
    if (match && access(dir.c_str(), W_OK) == 0) return dir;
  }
  return {};
}

// Huge-page bytes actually mapped for the VMA starting at addr, from smaps.
inline uint64_t smaps_huge_bytes(const void* addr) {
  std::ifstream f("/proc/self/smaps");
  std::string line;
  char hex[32];
  snprintf(hex, sizeof hex, "%lx-", reinterpret_cast<unsigned long>(addr));
  bool in = false;
  uint64_t kb = 0;
  while (std::getline(f, line)) {
    if (!line.empty() && std::isxdigit(static_cast<unsigned char>(line[0])) && line.find('-') != std::string::npos &&
        line.find(':') > line.find(' ')) {
      if (in) break;
      in = line.rfind(hex, 0) == 0;
      continue;
    }
    if (!in) continue;
    for (const char* key : {"AnonHugePages:", "ShmemPmdMapped:", "FilePmdMapped:", "Shared_Hugetlb:", "Private_Hugetlb:"}) {
      if (line.rfind(key, 0) == 0) kb += std::stoull(line.substr(std::strlen(key)));
    }
  }
  return kb * 1024;
}

// Reserves [base, base + size + align) PROT_NONE so the real mapping can be
// MAP_FIXED at an aligned address inside it (THP / hugetlb PMD mappings need
// aligned virtual addresses). trim() unmaps the unused head and tail.
struct Reservation {
  uint8_t* base = nullptr;
  size_t len = 0;
  uint8_t* aligned = nullptr;
  bool reserve(size_t size, size_t align, uint64_t& syscalls) {
    len = size + align;
    void* r = mmap(nullptr, len, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    syscalls++;
    if (r == MAP_FAILED) return false;
    base = static_cast<uint8_t*>(r);
    aligned = reinterpret_cast<uint8_t*>((reinterpret_cast<uintptr_t>(r) + align - 1) & ~(uintptr_t(align) - 1));
    return true;
  }
  void trim(size_t size, uint64_t& syscalls) {
    if (aligned > base) {
      munmap(base, size_t(aligned - base));
      syscalls++;
    }
    uint8_t* end = aligned + size;
    if (base + len > end) {
      munmap(end, size_t(base + len - end));
      syscalls++;
    }
  }
  void release() { munmap(base, len); }
};

inline Result create_region(const RegionSpec& s, Region& r) {
  r.size = s.size;
  const bool huge_tlb = s.pages == "2m" || s.pages == "1g";
  const bool thp = s.pages == "thp";
  if (s.pages != "4k" && !thp && !huge_tlb) return Result::fail("unknown pages: " + s.pages);
  r.page_size = s.pages == "2m" ? (size_t{2} << 20) : s.pages == "1g" ? (size_t{1} << 30) : 4096;
  if (s.size % r.page_size != 0) return Result::skip("region_size is not a multiple of the page size");
  const size_t align = s.pages == "1g" ? (size_t{1} << 30) : (size_t{2} << 20);

  // Supported pages per create (see the spec table).
  const auto& c = s.create;
  if (c == "shm_open" && huge_tlb) return Result::skip("shm_open supports 4k / thp only");
  if (c == "sysv" && (thp || s.pages == "1g")) return Result::skip("sysv supports 4k / 2m only");
  if (c == "anon_shared" && huge_tlb) return Result::skip("anon_shared supports 4k / thp only");
  if (c == "hugetlbfs" && !huge_tlb) return Result::skip("hugetlbfs supports 2m / 1g only");
  if (s.want_fd && (c == "sysv" || c == "anon_shared" || huge_tlb))
    return Result::skip("pwrite needs an fd-backed, non-hugetlb region (shm_open / memfd with 4k / thp)");

  // MAP_POPULATE in mmap unless the populate must follow madvise(MADV_HUGEPAGE).
  const bool map_populate = s.prefault == "populate" && !thp && c != "sysv";
  const int pop_flag = map_populate ? MAP_POPULATE : 0;
  if (s.prefault == "populate") r.populate_via = map_populate ? "MAP_POPULATE" : "MADV_POPULATE_WRITE";

  uint64_t& sc = r.setup_syscalls;
  void* addr = nullptr;
  uint64_t t0 = 0, t_map0 = 0, t_map1 = 0;
  auto now = [] {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return uint64_t(ts.tv_sec) * 1000000000ull + uint64_t(ts.tv_nsec);
  };
  t0 = now();

  if (c == "sysv") {
    int flags = IPC_CREAT | IPC_EXCL | 0600;
    if (huge_tlb) flags |= SHM_HUGETLB | SHM_HUGE_2MB;
    r.shmid = shmget(IPC_PRIVATE, s.size, flags);
    sc++;
    if (r.shmid < 0) {
      const int e = errno;
      if (e == EPERM)
        return Result::skip("shmget(SHM_HUGETLB): " + errstr(e) +
                            "; needs vm.hugetlb_shm_group = your gid, CAP_IPC_LOCK, or memlock >= region");
      if (e == ENOMEM || e == ENOSPC || e == EINVAL) return Result::skip("shmget: " + errstr(e) + " (not enough huge pages / shmmax?)");
      return Result::fail("shmget: " + errstr(e));
    }
    t_map0 = now();
    addr = shmat(r.shmid, nullptr, 0);
    t_map1 = now();
    sc++;
    // Mark for removal now: the segment lives until detach, and nothing is left on a crash.
    shmctl(r.shmid, IPC_RMID, nullptr);
    sc++;
    if (addr == reinterpret_cast<void*>(-1)) return Result::fail("shmat: " + errstr(errno));
    r.p = static_cast<uint8_t*>(addr);
    r.map_len = s.size;
  } else {
    int mflags = MAP_SHARED | pop_flag;
    if (c == "shm_open") {
      r.shm_name = "/wbench-" + std::to_string(getpid());
      r.fd = shm_open(r.shm_name.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
      sc++;
      if (r.fd < 0) return Result::fail("shm_open: " + errstr(errno));
    } else if (c == "memfd") {
      unsigned f = MFD_CLOEXEC;
      if (s.pages == "2m") f |= MFD_HUGETLB | MFD_HUGE_2MB;
      if (s.pages == "1g") f |= MFD_HUGETLB | MFD_HUGE_1GB;
      r.fd = memfd_create("wbench", f);
      sc++;
      if (r.fd < 0) {
        const int e = errno;
        if (huge_tlb) return Result::skip("memfd_create(MFD_HUGETLB): " + errstr(e));
        return Result::fail("memfd_create: " + errstr(e));
      }
    } else if (c == "hugetlbfs") {
      const std::string mnt = find_hugetlbfs(s.pages == "1g" ? s.hugetlbfs_1g : s.hugetlbfs_2m, r.page_size);
      if (mnt.empty()) return Result::skip("no writable hugetlbfs mount with pagesize " + s.pages);
      r.file_path = mnt + "/wbench-" + std::to_string(getpid());
      r.fd = open(r.file_path.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
      sc++;
      if (r.fd < 0) return Result::skip("open " + r.file_path + ": " + errstr(errno));
    } else if (c == "anon_shared") {
      mflags |= MAP_ANONYMOUS;
    } else {
      return Result::fail("unknown create: " + c);
    }
    if (r.fd >= 0) {
      sc++;
      if (ftruncate(r.fd, off_t(s.size)) != 0) {
        const int e = errno;
        if (huge_tlb) return Result::skip("ftruncate on hugetlb: " + errstr(e));
        return Result::fail("ftruncate: " + errstr(e));
      }
    }
    Reservation res;
    if (!res.reserve(s.size, align, sc)) return Result::fail("mmap reserve: " + errstr(errno));
    t_map0 = now();
    addr = mmap(res.aligned, s.size, PROT_READ | PROT_WRITE, mflags | MAP_FIXED, r.fd, 0);
    t_map1 = now();
    sc++;
    if (addr == MAP_FAILED) {
      const int e = errno;
      res.release();
      if (huge_tlb && (e == ENOMEM || e == EINVAL)) return Result::skip("mmap hugetlb: " + errstr(e) + " (huge pages reserved/free?)");
      return Result::fail("mmap: " + errstr(e));
    }
    res.trim(s.size, sc);
    r.p = static_cast<uint8_t*>(addr);
    r.map_len = s.size;
    // Unlink names now: the mapping and fd stay valid, nothing is left behind on a crash.
    if (!r.shm_name.empty()) {
      shm_unlink(r.shm_name.c_str());
      sc++;
    }
    if (!r.file_path.empty()) {
      unlink(r.file_path.c_str());
      sc++;
    }
  }

  if (thp) {
    sc++;
    if (madvise(r.p, r.size, MADV_HUGEPAGE) != 0) r.notes.push_back("madvise(MADV_HUGEPAGE): " + errstr(errno));
  }
  const uint64_t t1 = now();
  // With MAP_POPULATE the mmap call does the prefault: charge it to prefault_ns.
  if (map_populate) {
    r.create_ns = (t1 - t0) - (t_map1 - t_map0);
    r.prefault_ns = t_map1 - t_map0;
  } else {
    r.create_ns = t1 - t0;
  }
  return Result::ok();
}

inline Result prefault_region(const RegionSpec& s, Region& r) {
  auto now = [] {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return uint64_t(ts.tv_sec) * 1000000000ull + uint64_t(ts.tv_nsec);
  };
  const uint64_t t0 = now();
  const auto& pf = s.prefault;
  if (pf == "none") {
    r.populate_via = "none";
  } else if (pf == "populate") {
    if (r.populate_via == "MADV_POPULATE_WRITE") {
      r.setup_syscalls++;
      if (madvise(r.p, r.size, MADV_POPULATE_WRITE) != 0) {
        const int e = errno;
        if (e == ENOMEM) return Result::skip("MADV_POPULATE_WRITE: " + errstr(e) + " (not enough huge pages?)");
        return Result::fail("MADV_POPULATE_WRITE: " + errstr(e));
      }
    }
    // MAP_POPULATE: already done inside mmap (prefault_ns set there).
    if (r.populate_via == "MAP_POPULATE") return Result::ok();
  } else if (pf == "madvise") {
    r.setup_syscalls++;
    if (madvise(r.p, r.size, MADV_POPULATE_WRITE) == 0) {
      r.populate_via = "MADV_POPULATE_WRITE";
    } else if (errno == EINVAL) {
      r.setup_syscalls++;
      madvise(r.p, r.size, MADV_WILLNEED);
      r.populate_via = "MADV_WILLNEED";
    } else {
      return Result::fail("MADV_POPULATE_WRITE: " + errstr(errno));
    }
  } else if (pf == "touch") {
    const size_t step = r.page_size < 4096 ? 4096 : r.page_size;
    for (size_t off = 0; off < r.size; off += step) *reinterpret_cast<volatile uint8_t*>(r.p + off) = 0;
    r.populate_via = "touch";
  } else if (pf == "mlock") {
    r.setup_syscalls++;
    if (mlock(r.p, r.size) != 0) {
      const int e = errno;
      rlimit rl{};
      getrlimit(RLIMIT_MEMLOCK, &rl);
      return Result::skip("mlock: " + errstr(e) + " (RLIMIT_MEMLOCK=" +
                          (rl.rlim_cur == RLIM_INFINITY ? std::string("unlimited") : std::to_string(rl.rlim_cur)) + ")");
    }
    r.populate_via = "mlock";
  } else {
    return Result::fail("unknown prefault: " + pf);
  }
  r.prefault_ns = now() - t0;
  return Result::ok();
}

// Names this process could leave behind. Empty = clean.
inline std::vector<std::string> leftovers(const RegionSpec& s) {
  std::vector<std::string> out;
  const std::string tag = "wbench-" + std::to_string(getpid());
  std::vector<std::string> dirs = {"/dev/shm"};
  for (size_t ps : {size_t{2} << 20, size_t{1} << 30}) {
    const std::string d = find_hugetlbfs(ps == (size_t{1} << 30) ? s.hugetlbfs_1g : s.hugetlbfs_2m, ps);
    if (!d.empty()) dirs.push_back(d);
  }
  for (const auto& d : dirs) {
    if (DIR* dir = opendir(d.c_str())) {
      while (dirent* e = readdir(dir))
        if (std::string(e->d_name).rfind(tag, 0) == 0) out.push_back(d + "/" + e->d_name);
      closedir(dir);
    }
  }
  // SysV: a segment created by us (cpid) that still exists.
  std::istringstream in(read_file("/proc/sysvipc/shm"));
  std::string line;
  std::getline(in, line); // header
  while (std::getline(in, line)) {
    std::istringstream ls(line);
    long key, shmid, perms, size, cpid;
    if (ls >> key >> shmid >> perms >> size >> cpid && cpid == getpid())
      out.push_back("sysv shmid " + std::to_string(shmid));
  }
  return out;
}

inline void destroy_region(Region& r) {
  if (r.p) {
    if (r.shmid >= 0) shmdt(r.p);
    else munmap(r.p, r.map_len);
  }
  if (r.fd >= 0) close(r.fd);
  if (!r.shm_name.empty()) shm_unlink(r.shm_name.c_str()); // ENOENT expected: unlinked after mmap
  if (!r.file_path.empty()) unlink(r.file_path.c_str());
  r.p = nullptr;
  r.fd = -1;
}

} // namespace wb
