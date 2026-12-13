"""Readiness checks: settings known to spoil results, each with a one-line fix."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .model import Check
from .sources import is_unavailable, parse_cpulist

CheckFn = Callable[[dict[str, Any], dict[str, Any]], "Check | list[Check] | None"]
_extra: list[CheckFn] = []
EPP_DRIVERS = ("amd-pstate-epp", "intel_pstate")
HP_NEEDS = {"hugepages_2m": "2048kB", "hugepages_1g": "1048576kB"}


def register_check(fn: CheckFn) -> None:
    """fn(inventory dict, needs) -> Check | list[Check] | None."""
    _extra.append(fn)


def _g(d: Any, *path: str) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return None if is_unavailable(d) else d


def _values(v: Any) -> list[Any]:
    """A collapsed per-policy value: one value, or {policyN: value}."""
    if isinstance(v, dict):
        return list(v.values())
    return [] if v is None else [v]


def builtin(inv: dict[str, Any], needs: dict[str, Any]) -> list[Check]:
    s = inv.get("sections", {})
    st = inv.get("state", {})
    out: list[Check] = []
    add = out.append
    f = s.get("frequency", {})
    gov = _values(_g(f, "governor"))
    want = needs.get("governor", "performance")
    drivers = set(_values(_g(f, "driver")))
    epp = set(_values(_g(f, "epp")))
    epp_ok = drivers and drivers <= set(EPP_DRIVERS) and epp == {"performance"}
    if gov and any(g != want for g in gov) and not epp_ok:
        add(Check(id="governor-not-performance", level="warn", message=f"governor {sorted(set(gov))}, not {want!r}",
                  fix=f"cpupower frequency-set -g {want}  (NixOS: powerManagement.cpuFreqGovernor = \"{want}\";)"))
    if isinstance(_g(f, "governor"), dict):
        add(Check(id="mixed-governors", level="warn", message="cpufreq policies use different governors",
                  fix=f"cpupower frequency-set -g {want}"))
    if _g(s, "power", "on_ac") is False:
        add(Check(id="on-battery", level="warn", message="running on battery: clocks and power limits differ",
                  fix="plug in the charger"))
    if _g(f, "boost") is True:
        add(Check(id="boost-on", level="info", message="boost is on: more run-to-run variance",
                  fix="echo 0 | sudo tee /sys/devices/system/cpu/cpufreq/boost  (only for steadier numbers)"))
    thp = _g(s, "memory", "thp") or {}
    if needs.get("thp") and thp.get("enabled") == "never":
        add(Check(id="thp-never", level="warn", message="transparent huge pages disabled",
                  fix="echo madvise > /sys/kernel/mm/transparent_hugepage/enabled"))
    if needs.get("thp_shmem") and thp.get("shmem_enabled") in ("never", "deny"):
        add(Check(id="thp-shmem-never", level="warn", message=f"shmem THP is {thp.get('shmem_enabled')}",
                  fix=f"echo {needs['thp_shmem']} > /sys/kernel/mm/transparent_hugepage/shmem_enabled"))
    hp = _g(s, "memory", "hugepages") or {}
    for key, size in HP_NEEDS.items():
        n = needs.get(key)
        have = _g(hp, size, "nr") or 0
        if n and have < n:
            add(Check(id="no-hugepages", level="error", message=f"{have} huge pages of {size}, {n} needed",
                      fix=("boot.kernelParams = [ \"hugepagesz=1G\" \"hugepages=N\" ]; + reboot" if size == "1048576kB"
                           else f"sysctl vm.nr_hugepages={n}  (NixOS: boot.kernel.sysctl.\"vm.nr_hugepages\")")))
    mts = [m for m in _g(s, "memory", "mounts") or [] if m.get("type") == "hugetlbfs"]
    ok_sizes = {m.get("pagesize") for m in mts if m.get("writable") is True}
    for m in mts:
        if m.get("writable") is False:
            other = m.get("pagesize") in ok_sizes  # another mount of this page size is writable
            add(Check(id="hugetlbfs-not-writable", level="info" if other else "warn",
                      message=f"cannot create files in {m['mount']} (pagesize {m.get('pagesize')})"
                      + ("; another mount of this size is writable" if other else ""),
                      fix=f"mount with mode=1777 (or chown) {m['mount']}"))
    par = _g(s, "kernel", "sysctls", "kernel.perf_event_paranoid")
    if isinstance(par, int) and par > 2:
        add(Check(id="perf-paranoid", level="warn", message=f"perf_event_paranoid = {par}: no user counters",
                  fix="sysctl kernel.perf_event_paranoid=2 (or lower)"))
    elif isinstance(par, int) and par > -1:
        add(Check(id="perf-paranoid", level="info", message=f"perf_event_paranoid = {par}: no tracepoints",
                  fix="sysctl kernel.perf_event_paranoid=-1"))
    ml = needs.get("memlock_bytes")
    have = _g(s, "memory", "rlimits", "memlock_bytes")
    if ml and have != "unlimited" and isinstance(have, int) and have < ml:
        add(Check(id="memlock-low", level="error", message=f"RLIMIT_MEMLOCK {have} B < {ml} B",
                  fix="security.pam.loginLimits memlock unlimited (or ulimit -l unlimited); log in again"))
    if _g(s, "kernel", "irqbalance_running") and "isolcpus" in (_g(s, "kernel", "boot_params") or {}):
        add(Check(id="irqbalance-with-isolcpus", level="warn", message="irqbalance runs while isolcpus is set",
                  fix="stop irqbalance, or set IRQBALANCE_BANNED_CPULIST to the isolated CPUs"))
    x86 = _g(s, "os", "machine") in ("x86_64", "i686")
    cs = _g(s, "kernel", "clocksource", "current")
    if x86 and cs and cs != "tsc":
        add(Check(id="non-tsc-clocksource", level="warn", message=f"clock source is {cs}, not tsc",
                  fix="echo tsc > /sys/devices/system/clocksource/clocksource0/current_clocksource (if tsc is listed)"))
    if x86 and _g(s, "cpu", "invariant_tsc") is False:
        add(Check(id="no-invariant-tsc", level="warn", message="constant_tsc / nonstop_tsc missing: TSC timing unreliable",
                  fix="time with clock_gettime(CLOCK_MONOTONIC_RAW) instead"))
    smt = _g(s, "topology", "smt_control")
    if smt in ("off", "forceoff"):
        add(Check(id="smt-off", level="info", message=f"SMT is {smt}", fix="echo on > /sys/devices/system/cpu/smt/control"))
    cg = _g(s, "kernel", "cgroup") or {}
    cpu_max = cg.get("cpu.max")
    eff = cg.get("cpuset.cpus.effective")
    online = _g(s, "topology", "cpus")
    capped = isinstance(cpu_max, str) and not cpu_max.startswith("max")
    if isinstance(eff, str) and eff.strip() and online and len(parse_cpulist(eff)) < len(online):
        capped = True
    if capped:
        add(Check(id="cgroup-capped", level="warn", message=f"cgroup {cg.get('path')}: cpu.max={cpu_max}, cpuset={eff}",
                  fix="run outside the capped slice / container (systemd-run --user --scope -p CPUQuota= ...)"))
    virt = _g(s, "identity", "virtualization")
    if virt and virt != "none":
        add(Check(id="virtualised", level="warn", message=f"running under {virt}: timings include the hypervisor",
                  fix="run on bare metal for absolute numbers"))
    if is_unavailable(s.get("dimms")):
        add(Check(id="dimms-unknown", level="info", message=f"DIMMs unknown: {s['dimms']['unavailable']}",
                  fix="hostinv dimms   (asks for sudo once, saves ~/.local/share/hostinv/<host>.dmidecode.txt)"))
    elif isinstance(s.get("dimms"), dict) and s["dimms"].get("stale_warning"):
        add(Check(id="dimms-unknown", level="warn", message=s["dimms"]["stale_warning"], fix="hostinv dimms"))
    la = st.get("loadavg")
    if isinstance(la, list) and la[0] > 1.0:
        add(Check(id="busy-host", level="warn", message=f"load average {la[0]:.2f} > 1 at collection",
                  fix="close other work; see state.busy_procs"))
    return out


def check(inv: Any, needs: dict[str, Any] | None = None) -> list[Check]:
    d = inv.to_json() if hasattr(inv, "to_json") else inv
    needs = needs or {}
    out = builtin(d, needs)
    for fn in _extra:
        r = fn(d, needs)
        if isinstance(r, Check):
            out.append(r)
        elif r:
            out.extend(r)
    return out
