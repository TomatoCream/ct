"""Feasibility: which runs can't be made on this host, and why. Estimated time."""

from __future__ import annotations

import re
from typing import Any

from .host import find_hugetlbfs
from .suite import COPY_METHODS, FD_METHODS, FILL_METHODS, NEEDS, Run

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


def skip_reason(run: Run, host: dict[str, Any], host_cfg: dict[str, Any] | None = None) -> str | None:
    """None if the run can be made, else the reason it is skipped."""
    host_cfg = host_cfg or {}
    p = run.params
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
    if p["perf"] == "stat" and not isinstance(host.get("tools", {}).get("perf"), str):
        return "perf not available"
    if p["perf"] == "strace" and not isinstance(host.get("tools", {}).get("strace"), str):
        return "strace not available"
    return None


def estimate_s(run: Run) -> float:
    """Rough wall time of one run, all repeats."""
    p = run.params
    gbps = EST_GBPS.get(p["method"], 20.0)
    if p["method"] == "pwrite":
        gbps = min(gbps, p["msg_size"] / 400.0)  # ~400 ns per syscall
    pass_s = min(p["max_pass_s"], p["region_size"] / (gbps * 1e9))
    passes = 1 + p["warmup_passes"] + p["passes"]
    if p["perf"] == "strace":
        pass_s = p["max_pass_s"] if p["method"] == "pwrite" else pass_s
    setup = 0.15 + p["region_size"] / 4e9  # tsc calibration + populate
    return 0.2 + p["repeats"] * (setup + passes * pass_s)


def timeout_s(run: Run) -> float:
    """max_pass_s * (passes + warmup_passes + 2) + 30 s, per repeat."""
    p = run.params
    per = p["max_pass_s"] * (p["passes"] + p["warmup_passes"] + 2) + 30
    if p["perf"] == "strace":
        per *= 3
    return per * p["repeats"]
