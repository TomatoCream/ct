// Shared by every ct-core test kind: argument map, exit protocol, sizes,
// counter-event overrides, build facts.
#pragma once
#include <gnu/libc-version.h>

#include <cctype>
#include <cstdlib>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include "build_info.hpp"
#include "counters.hpp"
#include "json.hpp"

#ifdef CT_HAVE_AERON
extern "C" const char* aeron_version_full(void);
#endif

namespace ct {

// --key value pairs, keys with '-' turned into '_'.
using ArgMap = std::map<std::string, std::string>;

// Prints {"status":..., "reason":...} and exits: 0 ok, 2 skipped, 1 failed.
[[noreturn]] inline void finish(int code, const std::string& status, const std::string& reason) {
  J j = J::obj();
  j.set("status", status).set("reason", reason);
  std::cout << j.dump() << std::endl;
  std::exit(code);
}

inline size_t parse_size(const std::string& s) {
  if (s.empty()) throw std::runtime_error("empty size");
  size_t pos = 0;
  const double v = std::stod(s, &pos);
  std::string suf = s.substr(pos);
  for (auto& ch : suf) ch = char(std::tolower(ch));
  if (!suf.empty() && suf.back() == 'b') suf.pop_back();
  if (!suf.empty() && suf.back() == 'i') suf.pop_back();
  size_t mul = 1;
  if (suf == "k") mul = size_t{1} << 10;
  else if (suf == "m") mul = size_t{1} << 20;
  else if (suf == "g") mul = size_t{1} << 30;
  else if (!suf.empty()) throw std::runtime_error("bad size suffix: " + s);
  return size_t(v * double(mul));
}

// "llc_miss=4:0x4844:ls_any_fills_from_sys.dram_io_all,dtlb_miss=4:0xff45"
inline std::vector<EventSpec> parse_events(const std::string& s) {
  std::vector<EventSpec> out;
  size_t i = 0;
  while (i < s.size()) {
    size_t j = s.find(',', i);
    if (j == std::string::npos) j = s.size();
    const std::string item = s.substr(i, j - i);
    i = j + 1;
    const size_t eq = item.find('=');
    if (eq == std::string::npos) finish(1, "failed", "bad --events item: " + item);
    const std::string slot = item.substr(0, eq);
    std::string rest = item.substr(eq + 1);
    int sl = -1;
    for (int k = 0; k < kSlots; ++k)
      if (slot == kSlotNames[k]) sl = k;
    if (sl < 0) finish(1, "failed", "unknown counter slot: " + slot);
    const size_t c1 = rest.find(':');
    const size_t c2 = rest.find(':', c1 + 1);
    EventSpec e;
    e.slot = sl;
    e.type = uint32_t(std::stoul(rest.substr(0, c1)));
    e.config = std::stoull(rest.substr(c1 + 1, c2 == std::string::npos ? std::string::npos : c2 - c1 - 1), nullptr, 0);
    e.name = c2 == std::string::npos ? rest : rest.substr(c2 + 1);
    out.push_back(e);
  }
  return out;
}

inline J version_json() {
  J j = J::obj();
  j.set("name", "ct-core")
      .set("compiler", CT_COMPILER)
      .set("compiler_version", CT_COMPILER_VERSION)
      .set("flags", CT_FLAGS)
      .set("build_type", CT_BUILD_TYPE)
      .set("git_commit", CT_GIT_COMMIT)
      .set("git_dirty", CT_GIT_DIRTY != 0)
      .set("avx2",
#ifdef __AVX2__
           true
#else
           false
#endif
           )
      .set("avx512",
#ifdef __AVX512F__
           true
#else
           false
#endif
           )
      .set("glibc", gnu_get_libc_version());
  J media = J::arr();
  media.push("shm");
#ifdef CT_HAVE_AERON
  media.push("aeron_ipc").push("aeron_udp");
  j.set("aeron_version", aeron_version_full()).set("aeron_path", CT_AERON_PATH);
#endif
#ifdef CT_HAVE_UWS
  media.push("uws");
  j.set("uws_path", CT_UWS_PATH);
#endif
  j.set("media", media);
  const char* tun = std::getenv("GLIBC_TUNABLES");
  j.set("glibc_tunables_env", tun ? J(tun) : J());
  return j;
}


inline ArgMap parse_argv(int argc, char** argv) {
  ArgMap kv;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a.rfind("--", 0) != 0 || i + 1 >= argc) finish(1, "failed", "bad argument: " + a);
    a = a.substr(2);
    for (auto& ch : a)
      if (ch == '-') ch = '_';
    kv[a] = argv[++i];
  }
  return kv;
}

} // namespace ct
