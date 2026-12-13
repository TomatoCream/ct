"""Test kind "write": one writer stores messages into a shared-memory region.

Store method x region creation x page size x prefault x fence, at each msg_size.
C++: src/write/. Spec: plans/001_write.org.
"""

from __future__ import annotations

import re
from typing import Any, Literal

import polars as pl

from ..host import find_hugetlbfs
from .base import Kind, Strict, med, size_validator

FILL_METHODS = [
    "byte_loop", "u64_loop", "u64_unroll8", "autovec", "memset",
    "avx2", "avx2_nt", "avx512", "avx512_nt", "rep_stosb", "pwrite",
]
COPY_METHODS = ["memcpy", "avx2_copy", "avx512_copy", "avx512_nt_copy", "rep_movsb", "pwrite"]
METHODS = list(dict.fromkeys(FILL_METHODS + COPY_METHODS))
NT_METHODS = {"avx2_nt", "avx512_nt", "avx512_nt_copy"}
NEEDS = {m: "avx512" for m in METHODS if m.startswith("avx512")} | {m: "avx2" for m in METHODS if m.startswith("avx2")}
FD_METHODS = {"pwrite"}
COUNTER_COLS = ["cycles", "instructions", "llc_miss", "dtlb_miss", "page_faults"]


class WriteParams(Strict):
    method: Literal[tuple(METHODS)] | None = None  # type: ignore[valid-type]
    msg_size: int | None = None
    region_size: int | None = None
    align: int | None = None
    create: Literal["shm_open", "memfd", "sysv", "anon_shared", "hugetlbfs"] | None = None
    prefault: Literal["none", "populate", "madvise", "touch", "mlock"] | None = None
    pattern: Literal["fill", "stage"] | None = None
    fence: Literal["per_message", "per_block", "end"] | None = None
    warmup_passes: int | None = None
    passes: int | None = None
    max_pass_s: float | None = None
    threads: int | None = None
    reader: Literal["none", "same_l3", "cross_l3"] | None = None

    v_sizes = size_validator("msg_size", "region_size", "align")


PAGES_BY_CREATE = {
    "shm_open": {"4k", "thp"},
    "memfd": {"4k", "thp", "2m", "1g"},
    "sysv": {"4k", "2m"},
    "anon_shared": {"4k", "thp"},
    "hugetlbfs": {"2m", "1g"},
}
PAGE_BYTES = {"2m": 2 << 20, "1g": 1 << 30}
HP_DIR = {"2m": "2048kB", "1g": "1048576kB"}

# Rough single-core GB/s per method, only for the time estimate.
EST_GBPS = {"byte_loop": 5, "u64_loop": 10, "pwrite": 2}



def skip_reason(p: dict[str, Any], host: dict[str, Any], host_cfg: dict[str, Any]) -> str | None:
    """None if the run can be made, else the reason it is skipped."""
    m, create, pages = p["method"], p["create"], p["pages"]
    region = p["region_size"]

    if p.get("threads", 1) != 1:
        return "threads > 1 is not implemented yet"
    if p.get("reader", "none") != "none":
        return "reader is not implemented yet"
    if p["msg_size"] < 64 or p["msg_size"] % 64:
        return "msg_size must be a multiple of 64 and >= 64"
    if p["align"] % 64:
        return "align must be a multiple of 64"
    if p["msg_size"] > region:
        return "msg_size larger than region_size"
    if p["pattern"] == "fill" and m not in FILL_METHODS:
        return f"{m} is a copy method (pattern: stage)"
    if p["pattern"] == "stage" and m not in COPY_METHODS:
        return f"{m} is a fill method (pattern: fill)"

    flags = host.get("cpu", {}).get("flags", {})
    build = host.get("build", {})
    need = NEEDS.get(m)
    if need == "avx512" and not (flags.get("avx512f") and build.get("avx512", True)):
        return "no AVX-512"
    if need == "avx2" and not (flags.get("avx2") and build.get("avx2", True)):
        return "no AVX2"

    if pages not in PAGES_BY_CREATE[create]:
        return f"{create} supports {' / '.join(sorted(PAGES_BY_CREATE[create]))} only"
    if m in FD_METHODS and (create not in ("shm_open", "memfd") or pages in PAGE_BYTES):
        return "pwrite needs an fd-backed, non-hugetlb region (shm_open / memfd with 4k / thp)"

    mem = host.get("memory", {})
    if pages in PAGE_BYTES:
        if region % PAGE_BYTES[pages]:
            return f"region_size is not a multiple of {pages}"
        need_pages = region // PAGE_BYTES[pages]
        hp = mem.get("hugepages", {}).get(HP_DIR[pages], {})
        if hp.get("free", 0) < need_pages:
            return f"needs {need_pages} free {pages} huge pages, host has {hp.get('free', 0)} (of {hp.get('nr', 0)} reserved)"
        if create == "hugetlbfs":
            key = "hugetlbfs_1g" if pages == "1g" else "hugetlbfs_2m"
            if not find_hugetlbfs("1G" if pages == "1g" else "2M", host_cfg.get(key, "auto")):
                return f"no writable hugetlbfs mount with pagesize={pages.upper()}"
        if create == "sysv":
            gids = {str(g) for g in mem.get("user_gids", [])}
            ml = mem.get("memlock_bytes")
            if str(mem.get("hugetlb_shm_group")) not in gids and ml is not None and ml < region:
                return "SHM_HUGETLB needs vm.hugetlb_shm_group = your gid (or memlock >= region)"
    if pages == "thp":
        shm = mem.get("thp_shmem_enabled", "")
        if isinstance(shm, str) and re.search(r"\[(never|deny)\]", shm):
            return f"shmem THP disabled (shmem_enabled = {shm})"
    if p["prefault"] == "mlock":
        ml = mem.get("memlock_bytes")
        if ml is not None and ml < region:
            return f"mlock needs RLIMIT_MEMLOCK >= region ({ml} B)"
    return None



def estimate_s(p: dict[str, Any]) -> float:
    """Rough wall time of one run, all repeats."""
    gbps = EST_GBPS.get(p["method"], 20.0)
    if p["method"] == "pwrite":
        gbps = min(gbps, p["msg_size"] / 400.0)  # ~400 ns per syscall
    pass_s = min(p["max_pass_s"], p["region_size"] / (gbps * 1e9))
    passes = 1 + p["warmup_passes"] + p["passes"]
    if p["perf"] == "strace":
        pass_s = p["max_pass_s"] if p["method"] == "pwrite" else pass_s
    setup = 0.15 + p["region_size"] / 4e9  # tsc calibration + populate
    return 0.2 + p["repeats"] * (setup + passes * pass_s)



def timeout_s(p: dict[str, Any]) -> float:
    """max_pass_s * (passes + warmup_passes + 2) + 30 s, per repeat."""
    per = p["max_pass_s"] * (p["passes"] + p["warmup_passes"] + 2) + 30
    if p["perf"] == "strace":
        per *= 3
    return per * p["repeats"]


def _sum(rows: list[dict], key: str) -> float | None:
    vals = [r.get(key) for r in rows]
    if not vals or any(v is None for v in vals):
        return None
    return float(sum(vals))


def headline(passes: list[dict[str, Any]], tsc_hz: float | None = None) -> dict[str, Any]:
    """Headline numbers for one repeat from its pass rows.

    steady passes -> gb_per_s min/median/max, msgs/s, ns/msg, cycles/byte;
    first_touch is kept apart (ft_*); warmup is ignored.
    """
    steady = [p for p in passes if p["phase"] == "steady" and p["ns"] > 0]
    ft = [p for p in passes if p["phase"] == "first_touch" and p["ns"] > 0]
    out: dict[str, Any] = {}
    gbps = [p["bytes"] / p["ns"] for p in steady]
    out["gb_per_s_min"] = min(gbps) if gbps else None
    out["gb_per_s_median"] = med(gbps)
    out["gb_per_s_max"] = max(gbps) if gbps else None
    out["msgs_per_s_median"] = med([p["msgs"] / p["ns"] * 1e9 for p in steady])
    out["ns_per_msg_median"] = med([p["ns"] / p["msgs"] for p in steady if p["msgs"]])
    if tsc_hz:
        out["cycles_per_byte"] = med([p["ns"] * tsc_hz / 1e9 / p["bytes"] for p in steady])
    else:
        out["cycles_per_byte"] = med([p["tsc_cycles"] / p["bytes"] for p in steady if p.get("tsc_cycles")])
    out["core_cycles_per_byte"] = med([p["cycles"] / p["bytes"] for p in steady if p.get("cycles") is not None])
    out["freq_ghz"] = med([p["cycles"] / p["ns"] for p in steady if p.get("cycles") is not None])

    kib = _sum(steady, "bytes")
    for key in ("llc_miss", "dtlb_miss", "instructions"):
        tot = _sum(steady, key)
        out[f"{key}_per_kib"] = tot / (kib / 1024) if (tot is not None and kib) else None

    ftg = [p["bytes"] / p["ns"] for p in ft]
    out["ft_gb_per_s_min"] = min(ftg) if ftg else None
    out["ft_gb_per_s_median"] = med(ftg)
    out["ft_gb_per_s_max"] = max(ftg) if ftg else None
    faults = None
    if ft:
        f = ft[0].get("page_faults")
        faults = f if f is not None else ft[0].get("minflt")
    out["ft_page_faults"] = faults
    # extra time of the first pass over a steady pass of the same bytes, per fault
    if ft and faults and out["gb_per_s_median"]:
        extra = ft[0]["ns"] - ft[0]["bytes"] / out["gb_per_s_median"]
        out["ft_ns_per_fault"] = extra / faults
    else:
        out["ft_ns_per_fault"] = None

    all_p = [p for p in passes if p["phase"] != "first_touch"]
    msgs = _sum(steady, "msgs")
    sc = _sum(steady, "syscalls")
    out["syscalls_per_msg"] = sc / msgs if (sc is not None and msgs) else None
    out["minflt"] = _sum(all_p, "minflt")
    out["nivcsw"] = _sum(all_p, "nivcsw")
    out["truncated"] = any(p.get("truncated") for p in passes)
    return out


def passes_from_blocks(blocks: pl.DataFrame) -> list[dict[str, Any]]:
    """Aggregates blocks.csv rows into pass rows (ns = sum of block times)."""
    aggs = [pl.col("ns").sum(), pl.col("bytes").sum(), pl.col("msgs").sum(), pl.col("block").count().alias("blocks")]
    for c in COUNTER_COLS:
        if c in blocks.columns:
            aggs.append(pl.when(pl.col(c).null_count() == 0).then(pl.col(c).sum()).otherwise(None).alias(c))
    df = blocks.group_by(["repeat", "pass", "phase"], maintain_order=True).agg(aggs).sort(["repeat", "pass"])
    rows = df.to_dicts()
    for r in rows:
        r.setdefault("syscalls", None)
        r.setdefault("minflt", None)
        r.setdefault("nivcsw", None)
        r["truncated"] = False
    return rows




class Write(Kind):
    name = "write"
    about = "store messages into a shared-memory region (bandwidth, faults, fences)"
    params = WriteParams
    defaults = {
        "region_size": 128 << 20,  # the ring size in use
        "align": 64,
        "create": "shm_open",
        "prefault": "madvise",
        "pattern": "fill",
        "fence": "per_block",
        "warmup_passes": 1,
        "passes": 5,
        "max_pass_s": 5.0,
        "threads": 1,
        "reader": "none",
    }
    required = ("method", "msg_size")
    metric = "gb_per_s_median"
    metric_label = "GB/s"
    higher_is_better = True
    table_cols = ("method", "msg_size", "pattern", "create", "pages", "prefault", "fence",
                  "gb_per_s_median", "ns_per_msg_median", "ft_gb_per_s_median", "huge_bytes", "truncated")

    def normalize(self, p: dict[str, Any]) -> dict[str, Any]:
        m = p.get("method")
        # A method valid with only one pattern implies it (pattern matters only for pwrite).
        if m in FILL_METHODS and m not in COPY_METHODS:
            p["pattern"] = "fill"
        elif m in COPY_METHODS and m not in FILL_METHODS:
            p["pattern"] = "stage"
        if m not in NT_METHODS:
            p.pop("fence", None)
        return p

    def skip_reason(self, p, host, host_cfg):
        return skip_reason(p, host, host_cfg)

    def estimate_s(self, p):
        return estimate_s(p)

    def timeout_s(self, p):
        return timeout_s(p)

    def repeat_rows(self, core):
        rows = []
        for rep in core.get("repeats", []):
            row = {
                "create_ns": rep.get("create_ns"),
                "prefault_ns": rep.get("prefault_ns"),
                "huge_bytes": rep.get("huge_bytes"),
                "populate_via": rep.get("populate_via"),
            }
            row.update(headline(rep["passes"], core.get("tsc_hz")))
            rows.append(row)
        return rows

    def run_cols(self, core):
        return {k: core.get(k) for k in ("header_bytes", "payload_bytes", "stride", "msgs_per_pass", "stage_fill_ns")}

    def describe(self, p):
        return {"what": p.get("method"), "size": p.get("msg_size"), "where": f"{p.get('create')}/{p.get('pages')}"}

    def live(self, agg):
        g, ft = agg.get("gb_per_s_median"), agg.get("ft_gb_per_s_median")
        ns = agg.get("ns_per_msg_median")
        first = f"{g:.2f} GB/s {ns:.1f} ns/msg" if isinstance(g, (int, float)) and isinstance(ns, (int, float)) else "-"
        return first, (f"first touch {ft:.2f} GB/s" if isinstance(ft, (int, float)) else "")


KIND = Write()
