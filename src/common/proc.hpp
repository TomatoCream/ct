// /proc and errno helpers shared by every test kind.
#pragma once
#include <unistd.h>

#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>

namespace ct {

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

} // namespace ct
