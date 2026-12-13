"""memory: size, huge pages of every size (+ per node), THP, shm / hugetlbfs mounts, vm sysctls, limits."""

import os
import resource

from ..sources import Sources, bracketed, unavailable

SECTION = "memory"
CATEGORY = "settings"
RULES = [("mem_total_bytes", "hardware"), ("hugepages.*.free", "volatile"), ("hugepages.*.resv", "volatile"),
         ("hugepages.*.surplus", "volatile"), ("hugepages_per_node.*.*.free", "volatile"),
         ("hugepages_per_node.*.*.surplus", "volatile")]
SYSCTLS = {"vm.swappiness": "vm/swappiness", "vm.zone_reclaim_mode": "vm/zone_reclaim_mode",
           "vm.overcommit_memory": "vm/overcommit_memory", "vm.compaction_proactiveness": "vm/compaction_proactiveness",
           "vm.nr_hugepages": "vm/nr_hugepages", "vm.max_map_count": "vm/max_map_count",
           "vm.hugetlb_shm_group": "vm/hugetlb_shm_group", "kernel.numa_balancing": "kernel/numa_balancing"}


def meminfo(src: Sources) -> dict[str, int]:
    out = {}
    for line in (src.read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        parts = v.split()
        if parts and parts[0].isdigit():
            out[k] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1] == "kB" else 1)
    return out


def hugepage_sizes(src: Sources, base: str = "/sys/kernel/mm/hugepages") -> dict[str, dict]:
    out = {}
    for d in src.glob(f"{base}/hugepages-*kB"):
        name = d.rsplit("hugepages-", 1)[1]
        out[name] = {f.removesuffix("_hugepages"): src.get_int(f"{d}/{f}")
                     for f in ("nr_hugepages", "free_hugepages", "resv_hugepages", "surplus_hugepages")
                     if src.exists(f"{d}/{f}")}
    return out


def _limit(v: int) -> object:
    return "unlimited" if v == resource.RLIM_INFINITY else v


def mounts(src: Sources) -> list[dict]:
    out = []
    for line in (src.read("/proc/self/mountinfo") or "").splitlines():
        pre, _, post = line.partition(" - ")
        f = pre.split()
        g = post.split()
        if len(f) < 5 or len(g) < 3:
            continue
        mp, fstype, opts = f[4], g[0], f"{f[5]},{g[2]}"
        if fstype == "hugetlbfs" or (fstype == "tmpfs" and mp == "/dev/shm"):
            e: dict = {"mount": mp, "type": fstype, "options": opts}
            kv = dict(o.split("=", 1) for o in opts.split(",") if "=" in o)
            if fstype == "hugetlbfs":
                e["pagesize"] = kv.get("pagesize", "default")
            e["mode"] = kv.get("mode", unavailable("no mode= option"))
            e["writable"] = src.fact(f"writable:{mp}", lambda m=mp: os.access(m, os.W_OK))
            e["size_bytes"] = src.fact(f"statvfs:{mp}", lambda m=mp: (lambda s: s.f_blocks * s.f_frsize)(os.statvfs(m)))
            out.append(e)
    return out


def collect(src: Sources) -> dict:
    mi = meminfo(src)
    d: dict = {
        "mem_total_bytes": mi.get("MemTotal", unavailable("no MemTotal in /proc/meminfo")),
        "swap_total_bytes": mi.get("SwapTotal", unavailable("no SwapTotal")),
        "default_hugepage_bytes": mi.get("Hugepagesize", unavailable("no Hugepagesize")),
        "hugepages": hugepage_sizes(src) or unavailable("no /sys/kernel/mm/hugepages"),
    }
    per_node = {}
    for n in src.glob("/sys/devices/system/node/node[0-9]*"):
        hp = hugepage_sizes(src, f"{n}/hugepages")
        if hp:
            per_node[n.rsplit("/", 1)[1]] = hp
    if len(per_node) > 1:
        d["hugepages_per_node"] = per_node
    thp = "/sys/kernel/mm/transparent_hugepage"
    t = {f: bracketed(src.get(f"{thp}/{f}")) for f in ("enabled", "defrag", "shmem_enabled")}
    mthp = {}
    for p in src.glob(f"{thp}/hugepages-*kB"):
        v = src.read(f"{p}/enabled")
        if v is not None:
            mthp[p.rsplit("hugepages-", 1)[1]] = bracketed(v)
    if mthp:
        t["per_size"] = mthp
    d["thp"] = t
    d["mounts"] = mounts(src)
    d["sysctls"] = {k: src.get_int(f"/proc/sys/{p}") for k, p in SYSCTLS.items()}
    d["ksm_run"] = src.get_int("/sys/kernel/mm/ksm/run")
    d["rlimits"] = {
        "memlock_bytes": src.fact("rlimit_memlock", lambda: _limit(resource.getrlimit(resource.RLIMIT_MEMLOCK)[0])),
        "nofile": src.fact("rlimit_nofile", lambda: _limit(resource.getrlimit(resource.RLIMIT_NOFILE)[0])),
    }
    d["gids"] = src.fact("gids", lambda: sorted({os.getgid(), *os.getgroups()}))
    return d
