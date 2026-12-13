"""topology: packages, L3 groups, SMT siblings, NUMA; physical cores per L3 for placement."""

from ..sources import Sources, parse_cpulist, unavailable

SECTION = "topology"
CATEGORY = "hardware"
RULES = [("smt_control", "settings"), ("smt_active", "settings"), ("cpus", "settings")]
SYS = "/sys/devices/system/cpu"


def collect(src: Sources) -> dict:
    online = src.read(f"{SYS}/online")
    if online is not None:
        cpus = parse_cpulist(online)
    else:
        cpus = sorted(int(p.rsplit("cpu", 1)[1]) for p in src.glob(f"{SYS}/cpu[0-9]*"))
    if not cpus:
        return unavailable("no CPUs under /sys/devices/system/cpu")
    packages: dict[str, list[int]] = {}
    siblings: dict[str, list[int]] = {}
    l3: dict[str, list[int]] = {}
    per_cpu: dict[str, dict] = {}
    for c in cpus:
        t = f"{SYS}/cpu{c}/topology"
        pkg = src.read(f"{t}/physical_package_id")
        packages.setdefault(pkg if pkg is not None else "0", []).append(c)
        sib = src.read(f"{t}/thread_siblings_list")
        siblings[str(c)] = parse_cpulist(sib) if sib else [c]
        info = {}
        for f in ("core_id", "die_id", "cluster_id"):
            v = src.read(f"{t}/{f}")
            if v is not None:
                info[f] = int(v) if v.lstrip("-").isdigit() else v
        per_cpu[str(c)] = info
        for idx in src.glob(f"{SYS}/cpu{c}/cache/index*"):
            if src.read(f"{idx}/level") == "3":
                sh = src.read(f"{idx}/shared_cpu_list")
                if sh:
                    l3.setdefault(sh, parse_cpulist(sh))
    groups = sorted(l3.values(), key=lambda g: g[0]) or [cpus]
    by_l3 = []
    for g in groups:
        firsts = sorted({min(siblings.get(str(c), [c])) for c in g})
        by_l3.append(firsts)
    numa = {}
    for n in src.glob("/sys/devices/system/node/node[0-9]*"):
        cl = src.read(f"{n}/cpulist")
        numa[n.rsplit("/", 1)[1]] = parse_cpulist(cl) if cl else []
    return {
        "cpus": cpus,
        "packages": packages,
        "l3_groups": groups,
        "smt_siblings": siblings,
        "physical_cores_by_l3": by_l3,
        "numa_nodes": numa or unavailable("no /sys/devices/system/node"),
        "cores": per_cpu,
        "smt_control": src.get(f"{SYS}/smt/control"),
        "smt_active": src.get(f"{SYS}/smt/active"),
    }
