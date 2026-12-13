"""kernel: boot parameters that matter, sysctls, clock source, irqbalance, cgroup caps, own affinity."""

import os

from ..sources import Sources, parse_cpulist, unavailable
from .os import parse_cmdline

SECTION = "kernel"
CATEGORY = "settings"
RULES = [("clocksource.available", "platform")]
PARAMS = ["isolcpus", "nohz_full", "rcu_nocbs", "irqaffinity", "mitigations", "hugepagesz", "hugepages",
          "default_hugepagesz", "amd_pstate", "intel_pstate", "processor.max_cstate", "idle", "transparent_hugepage"]
SYSCTLS = {"kernel.perf_event_paranoid": "kernel/perf_event_paranoid", "kernel.kptr_restrict": "kernel/kptr_restrict",
           "kernel.nmi_watchdog": "kernel/nmi_watchdog", "kernel.sched_autogroup_enabled": "kernel/sched_autogroup_enabled",
           "kernel.timer_migration": "kernel/timer_migration", "kernel.sched_rt_runtime_us": "kernel/sched_rt_runtime_us"}


def running(src: Sources, comm: str) -> bool:
    return any(src.read(p) == comm for p in src.glob("/proc/[0-9]*/comm"))


def cgroup(src: Sources) -> object:
    txt = src.read("/proc/self/cgroup")
    if txt is None:
        return unavailable(src.why("/proc/self/cgroup"))
    path = next((ln.split("::", 1)[1] for ln in txt.splitlines() if ln.startswith("0::")), None)
    if path is None:
        return unavailable("cgroup v1 only")
    base = "/sys/fs/cgroup" + path.rstrip("/")
    out: dict = {"path": path}
    for f in ("cpu.max", "cpuset.cpus.effective", "memory.max"):
        v = src.read(f"{base}/{f}")
        out[f] = v if v is not None else unavailable(src.why(f"{base}/{f}"))
    return out


def collect(src: Sources) -> dict:
    cmd = src.read("/proc/cmdline") or ""
    p = parse_cmdline(cmd)
    d: dict = {"boot_params": {k: p[k] for k in PARAMS if k in p}}
    d["sysctls"] = {k: src.get_int(f"/proc/sys/{v}") for k, v in SYSCTLS.items()}
    cs = "/sys/devices/system/clocksource/clocksource0"
    d["clocksource"] = {"current": src.get(f"{cs}/current_clocksource"),
                        "available": src.get(f"{cs}/available_clocksource")}
    d["irqbalance_running"] = running(src, "irqbalance")
    d["rdpmc"] = src.get("/sys/bus/event_source/devices/cpu/rdpmc")
    d["cgroup"] = cgroup(src)
    aff = src.fact("affinity", lambda: sorted(os.sched_getaffinity(0)))
    d["affinity"] = aff
    online = src.read("/sys/devices/system/cpu/online")
    if isinstance(aff, list) and online:
        d["affinity_is_all_online"] = sorted(aff) == parse_cpulist(online)
    return d
