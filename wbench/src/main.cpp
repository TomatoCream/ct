// wbench-core: one run per process. See README.org for the interface.
#include <gnu/libc-version.h>
#include <sched.h>
#include <stdlib.h>
#include <sys/stat.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "build_info.hpp"
#include "counters.hpp"
#include "json.hpp"
#include "message.hpp"
#include "methods.hpp"
#include "region.hpp"
#include "timing.hpp"

namespace wb {
namespace {

struct Params {
  std::string run_id = "r0000-manual";
  std::string method = "memset";
  size_t msg_size = 64;
  size_t region_size = size_t{1} << 30;
  size_t align = 64;
  std::string create = "shm_open";
  std::string pages = "4k";
  std::string prefault = "populate";
  std::string pattern = "fill";
  std::string fence = "per_block";
  int warmup_passes = 1;
  int passes = 5;
  int repeats = 3;
  double max_pass_s = 5;
  std::string perf = "counters";
  int cpu = -1;
  int threads = 1;
  std::string reader = "none";
  std::string out = ".";
  std::string hugetlbfs_2m = "auto";
  std::string hugetlbfs_1g = "auto";
  std::string events; // slot=type:config[:name],...
};

[[noreturn]] void finish(int code, const std::string& status, const std::string& reason) {
  J j = J::obj();
  j.set("status", status).set("reason", reason);
  std::cout << j.dump() << std::endl;
  std::exit(code);
}

size_t parse_size(const std::string& s) {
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

Params parse_args(int argc, char** argv) {
  Params p;
  std::map<std::string, std::string> kv;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a.rfind("--", 0) != 0 || i + 1 >= argc) finish(1, "failed", "bad argument: " + a);
    a = a.substr(2);
    std::replace(a.begin(), a.end(), '-', '_');
    kv[a] = argv[++i];
  }
  for (const auto& [k, v] : kv) {
    try {
      if (k == "run_id") p.run_id = v;
      else if (k == "method") p.method = v;
      else if (k == "msg_size") p.msg_size = parse_size(v);
      else if (k == "region_size") p.region_size = parse_size(v);
      else if (k == "align") p.align = parse_size(v);
      else if (k == "create") p.create = v;
      else if (k == "pages") p.pages = v;
      else if (k == "prefault") p.prefault = v;
      else if (k == "pattern") p.pattern = v;
      else if (k == "fence") p.fence = v;
      else if (k == "warmup_passes") p.warmup_passes = std::stoi(v);
      else if (k == "passes") p.passes = std::stoi(v);
      else if (k == "repeats") p.repeats = std::stoi(v);
      else if (k == "max_pass_s") p.max_pass_s = std::stod(v);
      else if (k == "perf") p.perf = v;
      else if (k == "cpu") p.cpu = std::stoi(v);
      else if (k == "threads") p.threads = std::stoi(v);
      else if (k == "reader") p.reader = v;
      else if (k == "out") p.out = v;
      else if (k == "hugetlbfs_2m") p.hugetlbfs_2m = v;
      else if (k == "hugetlbfs_1g") p.hugetlbfs_1g = v;
      else if (k == "events") p.events = v;
      else finish(1, "failed", "unknown argument: --" + k);
    } catch (const std::exception& e) {
      finish(1, "failed", "bad value for --" + k + ": " + v + " (" + e.what() + ")");
    }
  }
  return p;
}

// "llc_miss=4:0x4844:ls_any_fills_from_sys.dram_io_all,dtlb_miss=4:0xff45"
std::vector<EventSpec> parse_events(const std::string& s) {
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

J version_json() {
  J j = J::obj();
  j.set("name", "wbench-core")
      .set("compiler", WBENCH_COMPILER)
      .set("compiler_version", WBENCH_COMPILER_VERSION)
      .set("flags", WBENCH_FLAGS)
      .set("build_type", WBENCH_BUILD_TYPE)
      .set("git_commit", WBENCH_GIT_COMMIT)
      .set("git_dirty", WBENCH_GIT_DIRTY != 0)
      .set("avx2", kHaveAvx2)
      .set("avx512", kHaveAvx512)
      .set("glibc", gnu_get_libc_version());
  const char* tun = std::getenv("GLIBC_TUNABLES");
  j.set("glibc_tunables_env", tun ? J(tun) : J());
  return j;
}

struct BlockRow {
  int repeat, pass;
  const char* phase;
  uint64_t block, offset, t_ns, ns, bytes, msgs;
  Sample d; // counter deltas
  bool have_pf;
};

struct PassRow {
  int repeat, pass;
  const char* phase;
  uint64_t ns = 0, tsc = 0, bytes = 0, msgs = 0, blocks = 0, syscalls = 0;
  bool truncated = false;
  Sample d;
  Rusage ru;
};

J pass_json(const PassRow& r, const Counters& ctr) {
  J j = J::obj();
  j.set("repeat", r.repeat).set("pass", r.pass).set("phase", r.phase).set("ns", r.ns).set("tsc_cycles", r.tsc);
  j.set("bytes", r.bytes).set("msgs", r.msgs).set("blocks", r.blocks).set("truncated", r.truncated);
  j.set("syscalls", r.syscalls);
  for (int k = 0; k < kSlots; ++k) j.set(kSlotNames[k], ctr.enabled && r.d.have[k] ? J(r.d.v[k]) : J());
  j.set("minflt", r.ru.minflt).set("majflt", r.ru.majflt).set("nvcsw", r.ru.nvcsw).set("nivcsw", r.ru.nivcsw);
  return j;
}

int run(Params P) {
  // 1. Pin before anything else.
  if (P.cpu >= 0) {
    if (auto e = pin_to_cpu(P.cpu); !e.empty()) finish(1, "failed", e);
  }
  // 2. Validate.
  const MethodInfo* M = find_method(P.method);
  if (!M) finish(1, "failed", "unknown method: " + P.method);
  if (P.threads != 1) finish(2, "skipped", "threads > 1 is not implemented yet");
  if (P.reader != "none") finish(2, "skipped", "reader is not implemented yet");
  if (!M->fn) finish(2, "skipped", M->needs == "avx512" ? "no AVX-512" : "no AVX2");
  if (M->needs == "avx512" && !__builtin_cpu_supports("avx512f")) finish(2, "skipped", "no AVX-512 on this CPU");
  if (M->needs == "avx2" && !__builtin_cpu_supports("avx2")) finish(2, "skipped", "no AVX2 on this CPU");
  if (P.pattern != "fill" && P.pattern != "stage") finish(1, "failed", "pattern must be fill or stage");
  if (P.pattern == "fill" && !M->fill) finish(2, "skipped", P.method + " is a copy method (pattern: stage)");
  if (P.pattern == "stage" && !M->stage) finish(2, "skipped", P.method + " is a fill method (pattern: fill)");
  if (P.fence != "per_message" && P.fence != "per_block" && P.fence != "end")
    finish(1, "failed", "fence must be per_message, per_block or end");
  Layout L;
  if (auto e = make_layout(P.region_size, P.msg_size, P.align, L); !e.empty()) finish(2, "skipped", e);
  if (P.passes < 1 || P.repeats < 1 || P.warmup_passes < 0) finish(1, "failed", "passes/repeats must be >= 1");

  const bool nt = M->nt;
  const int fence = !nt ? 0 : P.fence == "per_message" ? 1 : P.fence == "per_block" ? 2 : 3;

  const double tsc_hz = calibrate_tsc_hz();
  const double ns_per_tsc = 1e9 / tsc_hz;
  const uint64_t max_pass_tsc = uint64_t(P.max_pass_s * tsc_hz);

  // Staging buffer, 64 B aligned, kept hot.
  std::unique_ptr<uint8_t, decltype(&free)> stage(static_cast<uint8_t*>(aligned_alloc(64, (L.msg_size + 63) / 64 * 64)), &free);
  std::memset(stage.get(), 0, L.msg_size);

  // Calibration: stage fill only (no copy), on up to 64 MiB worth of messages.
  double stage_fill_ns = 0;
  if (P.pattern == "stage") {
    BlockCtx c{};
    c.msg_size = L.msg_size;
    c.stage = stage.get();
    c.t_write = 1;
    const uint64_t n = std::max<uint64_t>(1024, std::min<uint64_t>(L.msgs_per_pass, (64ull << 20) / L.msg_size));
    c.n = n / 4;
    wbench_block_stage_only(&c); // warm
    c.n = n;
    const uint64_t t0 = tsc_start();
    wbench_block_stage_only(&c);
    const uint64_t t1 = tsc_end();
    stage_fill_ns = double(t1 - t0) * ns_per_tsc / double(n);
  }

  Counters ctr;
  if (P.perf == "counters") ctr.open(parse_events(P.events));

  mkdir(P.out.c_str(), 0755);
  std::ofstream blocks_csv(P.out + "/blocks.csv");
  blocks_csv << "run_id,repeat,pass,phase,block,offset_bytes,t_ns,ns,bytes,msgs,gb_per_s,cycles,instructions,llc_miss,"
                "dtlb_miss,page_faults\n";

  RegionSpec rs;
  rs.create = P.create;
  rs.pages = P.pages;
  rs.prefault = P.prefault;
  rs.size = L.region_size;
  rs.hugetlbfs_2m = P.hugetlbfs_2m;
  rs.hugetlbfs_1g = P.hugetlbfs_1g;
  rs.want_fd = M->needs_fd;

  J repeats_j = J::arr();
  J counters_j = J::arr();
  std::string fail_reason;

  for (int rep = 0; rep < P.repeats; ++rep) {
    J cj = J::obj();
    cj.set("repeat", rep);
    J smaps_j = J::obj();
    smaps_j.set("before_create", smaps_rollup_now());

    Region R;
    Result res = create_region(rs, R);
    if (res.outcome == Outcome::Ok) res = prefault_region(rs, R);
    if (res.outcome != Outcome::Ok) {
      destroy_region(R);
      if (res.outcome == Outcome::Skip) finish(2, "skipped", res.reason);
      finish(1, "failed", res.reason);
    }
    smaps_j.set("after_prefault", smaps_rollup_now());
    const uint64_t huge_after_prefault = smaps_huge_bytes(R.p);
    J status_j = J::obj();
    status_j.set("after_prefault", status_now());

    BlockCtx c{};
    c.base = R.p;
    c.stride = L.stride;
    c.msg_size = L.msg_size;
    c.stage = stage.get();
    c.fd = R.fd;
    c.fence_per_msg = fence == 1;

    // Value-initialised (so touched) before timing: no page faults from the row buffer.
    std::vector<BlockRow> rows(size_t(L.blocks_per_pass) * size_t(1 + P.warmup_passes + P.passes));
    size_t nrows = 0;
    J passes_j = J::arr();
    J phases_j = J::obj();
    uint64_t huge_after_ft = 0;
    uint64_t max_written = 0;
    uint64_t run_t0 = 0;

    const int total_passes = 1 + P.warmup_passes + P.passes;
    for (int pass = 0; pass < total_passes; ++pass) {
      const char* phase = pass == 0 ? "first_touch" : pass <= P.warmup_passes ? "warmup" : "steady";
      const bool ft = pass == 0;
      PassRow pr{};
      pr.repeat = rep;
      pr.pass = pass;
      pr.phase = phase;
      const Rusage ru0 = rusage_now();
      const auto vm0 = vmstat_now();
      Sample s0, s_pass0, s1;
      if (ctr.enabled) {
        ctr.sample_all(s0);
        s_pass0 = s0;
      }
      const uint64_t sys0 = c.syscalls;
      const uint64_t pass_t0 = tsc_start();
      if (pass == 0) run_t0 = pass_t0;
      uint64_t last_end = pass_t0;
      uint64_t written = 0;
      for (uint64_t b = 0; b < L.blocks_per_pass; ++b) {
        const uint64_t seq0 = b * L.msgs_per_block;
        const uint64_t n = std::min<uint64_t>(L.msgs_per_block, L.msgs_per_pass - seq0);
        const bool natural_last = b + 1 == L.blocks_per_pass;
        const bool over = (last_end - pass_t0) > max_pass_tsc;
        const bool last = natural_last || over;
        c.seq0 = seq0;
        c.n = n;
        const uint64_t t0 = tsc_start();
        c.t_write = t0;
        M->fn(&c);
        if (fence == 2 || (fence == 3 && last)) _mm_sfence();
        asm volatile("" ::: "memory");
        const uint64_t t1 = tsc_end();
        last_end = t1;
        if (c.err) {
          fail_reason = "pwrite failed: " + (c.err > 0 ? errstr(c.err) : std::string("short write"));
          break;
        }
        BlockRow row{rep, pass, phase, b, seq0 * L.stride, uint64_t(double(t0 - run_t0) * ns_per_tsc),
                     uint64_t(double(t1 - t0) * ns_per_tsc), n * L.msg_size, n, {}, false};
        if (ctr.enabled) {
          ctr.sample_hw(s1);
          if (ft) {
            ctr.sample_sw(s1);
            row.have_pf = true;
          }
          for (int k = 0; k < kSlots; ++k) {
            row.d.v[k] = s1.v[k] - s0.v[k];
            row.d.have[k] = s1.have[k];
          }
          if (!ft) // sw slots not re-read: keep s0 sw values
            for (int k = kPageFaults; k < kSlots; ++k) s1.v[k] = s0.v[k];
          s0 = s1;
        }
        rows[nrows++] = row;
        written += n;
        pr.blocks++;
        if (last) {
          pr.truncated = !natural_last;
          break;
        }
      }
      const uint64_t pass_t1 = last_end;
      pr.tsc = pass_t1 - pass_t0;
      pr.ns = uint64_t(double(pr.tsc) * ns_per_tsc);
      pr.msgs = written;
      pr.bytes = written * L.msg_size;
      pr.syscalls = c.syscalls - sys0;
      pr.ru = rusage_now() - ru0;
      if (ctr.enabled) {
        Sample e;
        ctr.sample_all(e);
        for (int k = 0; k < kSlots; ++k) {
          pr.d.v[k] = e.v[k] - s_pass0.v[k];
          pr.d.have[k] = e.have[k];
        }
      }
      max_written = std::max(max_written, written);
      passes_j.push(pass_json(pr, ctr));
      // Per-phase counters (summed over the phase's passes).
      J ph = J::obj();
      ph.set("pass", pass).set("phase", phase);
      J ru = J::obj();
      ru.set("minflt", pr.ru.minflt).set("majflt", pr.ru.majflt).set("nvcsw", pr.ru.nvcsw).set("nivcsw", pr.ru.nivcsw);
      ph.set("rusage", ru).set("vmstat_delta", diff(vmstat_now(), vm0));
      J pj = J::obj();
      for (int k = 0; k < kSlots; ++k) pj.set(kSlotNames[k], ctr.enabled && pr.d.have[k] ? J(pr.d.v[k]) : J());
      ph.set("perf", pj);
      phases_j.set("pass" + std::to_string(pass), ph);
      if (ft) {
        huge_after_ft = smaps_huge_bytes(R.p);
        smaps_j.set("after_first_touch", smaps_rollup_now());
      }
      if (!fail_reason.empty()) break;
    }

    // Verify a sample: every 4097th message, plus first and last written.
    uint64_t checked = 0;
    std::string verr;
    if (fail_reason.empty() && max_written > 0) {
      auto check = [&](uint64_t seq) {
        if (!verr.empty()) return;
        const std::string e = verify_msg(R.p + seq * L.stride, seq, L.msg_size);
        ++checked;
        if (!e.empty()) verr = "verify message " + std::to_string(seq) + ": " + e;
      };
      for (uint64_t s = 0; s < max_written; s += 4097) check(s);
      check(max_written - 1);
    }
    smaps_j.set("end", smaps_rollup_now());
    status_j.set("end", status_now());
    destroy_region(R);
    const auto left = leftovers(rs);

    // blocks.csv
    for (size_t ri = 0; ri < nrows; ++ri) {
      const auto& r = rows[ri];
      blocks_csv << P.run_id << ',' << r.repeat << ',' << r.pass << ',' << r.phase << ',' << r.block << ',' << r.offset
                 << ',' << r.t_ns << ',' << r.ns << ',' << r.bytes << ',' << r.msgs << ','
                 << (r.ns ? double(r.bytes) / double(r.ns) : 0.0);
      for (int k : {int(kCycles), int(kInstructions), int(kLlcMiss), int(kDtlbMiss), int(kPageFaults)}) {
        blocks_csv << ',';
        if (ctr.enabled && r.d.have[k] && (k != kPageFaults || r.have_pf)) blocks_csv << r.d.v[k];
      }
      blocks_csv << '\n';
    }

    J rj = J::obj();
    rj.set("repeat", rep)
        .set("create_ns", R.create_ns)
        .set("prefault_ns", R.prefault_ns)
        .set("populate_via", R.populate_via)
        .set("huge_bytes", huge_after_ft)
        .set("huge_bytes_after_prefault", huge_after_prefault)
        .set("setup_syscalls", R.setup_syscalls)
        .set("verify_checked", checked)
        .set("verify_error", verr.empty() ? J() : J(verr))
        .set("passes", passes_j);
    J notes = J::arr();
    for (const auto& n : R.notes) notes.push(n);
    rj.set("notes", notes);
    J lj = J::arr();
    for (const auto& l : left) lj.push(l);
    rj.set("leftovers", lj);
    repeats_j.push(rj);

    cj.set("phases", phases_j).set("smaps_rollup", smaps_j).set("status", status_j);
    counters_j.push(cj);

    if (fail_reason.empty() && !verr.empty()) fail_reason = verr;
    if (fail_reason.empty() && !left.empty()) fail_reason = "region left behind: " + left.front();
    if (!fail_reason.empty()) break;
  }
  blocks_csv.close();
  ctr.finish();

  J events = J::arr();
  for (const auto& c : ctr.ctrs) {
    J e = J::obj();
    e.set("slot", kSlotNames[c.spec.slot]).set("name", c.spec.name).set("type", c.spec.type).set("config", c.spec.config);
    e.set("ok", c.fd >= 0).set("error", c.error.empty() ? J() : J(c.error));
    e.set("read", c.rdpmc_used ? (c.read_fallback ? "rdpmc+read" : "rdpmc") : (c.fd >= 0 ? "read" : "none"));
    e.set("multiplexed", c.multiplexed);
    events.push(e);
  }
  {
    J cf = J::obj();
    cf.set("run_id", P.run_id).set("events", events).set("repeats", counters_j);
    std::ofstream(P.out + "/counters.json") << cf.dump() << '\n';
  }

  J sum = J::obj();
  sum.set("status", fail_reason.empty() ? "ok" : "failed");
  sum.set("reason", fail_reason.empty() ? J() : J(fail_reason));
  sum.set("run_id", P.run_id);
  J params = J::obj();
  params.set("method", P.method)
      .set("msg_size", L.msg_size)
      .set("region_size", L.region_size)
      .set("align", L.align)
      .set("create", P.create)
      .set("pages", P.pages)
      .set("prefault", P.prefault)
      .set("pattern", P.pattern)
      .set("fence", nt ? J(P.fence) : J())
      .set("warmup_passes", P.warmup_passes)
      .set("passes", P.passes)
      .set("repeats", P.repeats)
      .set("max_pass_s", P.max_pass_s)
      .set("perf", P.perf)
      .set("threads", P.threads)
      .set("reader", P.reader);
  sum.set("params", params);
  sum.set("cpu", sched_getcpu()).set("tsc_hz", tsc_hz).set("stage_fill_ns", P.pattern == "stage" ? J(stage_fill_ns) : J());
  sum.set("header_bytes", kHeader)
      .set("payload_bytes", L.msg_size - kHeader)
      .set("stride", L.stride)
      .set("msgs_per_pass", L.msgs_per_pass)
      .set("msgs_per_block", L.msgs_per_block)
      .set("blocks_per_pass", L.blocks_per_pass)
      .set("nt", nt)
      .set("counters", events)
      .set("build", version_json())
      .set("repeats", repeats_j);
  std::cout << sum.dump() << std::endl;
  return fail_reason.empty() ? 0 : 1;
}

} // namespace
} // namespace wb

int main(int argc, char** argv) {
  if (argc == 2 && std::string(argv[1]) == "--version") {
    std::cout << wb::version_json().dump() << std::endl;
    return 0;
  }
  if (argc == 2 && std::string(argv[1]) == "--methods") {
    wb::J a = wb::J::arr();
    for (const auto& m : wb::kMethods) {
      wb::J j = wb::J::obj();
      j.set("name", m.name).set("compiled", m.fn != nullptr).set("fill", m.fill).set("stage", m.stage).set("nt", m.nt);
      j.set("needs_fd", m.needs_fd).set("needs", m.needs);
      a.push(j);
    }
    std::cout << a.dump() << std::endl;
    return 0;
  }
  try {
    return wb::run(wb::parse_args(argc, argv));
  } catch (const std::exception& e) {
    wb::finish(1, "failed", e.what());
  }
}
