"""State snapshot: cheap (sysfs / procfs only, no commands), taken with every benchmark run."""

from __future__ import annotations

import os
import time
from typing import Any

from .collectors.frequency import boost, policies
from .collectors.power import on_ac
from .sources import Sources, bracketed, unavailable

SYS = "/sys/devices/system/cpu"
TEMP_SENSORS = ("k10temp", "coretemp", "zenpower", "acpitz")
_prev: dict[str, Any] = {}  # busy_procs: previous /proc tick counts per Sources root


def _set(vals: list[Any]) -> Any:
    s = sorted({v for v in vals if v is not None})
    return s[0] if len(s) == 1 else s


def temps(src: Sources) -> dict[str, float]:
    out = {}
    for hw in src.glob("/sys/class/hwmon/hwmon*"):
        name = src.read(f"{hw}/name")
        if name not in TEMP_SENSORS:
            continue
        for t in src.glob(f"{hw}/temp*_input"):
            v = src.read(t)
            if v is None or not v.lstrip("-").isdigit():
                continue
            label = src.read(t.replace("_input", "_label")) or t.rsplit("/", 1)[1].removesuffix("_input")
            key = f"{name}.{label}"
            if key in out:
                key = f"{name}.{hw.rsplit('/', 1)[1]}.{label}"
            out[key] = int(v) / 1000
    return out


def _procs(src: Sources) -> dict[str, tuple[str, int, int]]:
    """pid -> (comm, utime+stime ticks, ppid)."""
    out = {}
    for p in src.glob("/proc/[0-9]*/stat"):
        txt = src.read(p)
        if not txt:
            continue
        head, _, rest = txt.rpartition(")")
        comm = head.split("(", 1)[-1]
        f = rest.split()
        try:
            out[p.split("/")[2]] = (comm, int(f[11]) + int(f[12]), int(f[1]))
        except (IndexError, ValueError):
            continue
    return out


def busy_procs(src: Sources, n: int = 5) -> list[dict[str, Any]]:
    now = time.monotonic()
    procs = _procs(src)
    me = str(os.getpid()) if src.live else ""
    mine = {me}
    changed = True
    while changed:  # the caller's own process tree
        changed = False
        for pid, (_, _, ppid) in procs.items():
            if str(ppid) in mine and pid not in mine:
                mine.add(pid)
                changed = True
    key = str(src.root)
    prev_t, prev = _prev.get(key, (None, {}))
    _prev[key] = (now, procs)
    hz = os.sysconf("SC_CLK_TCK")
    rows = []
    for pid, (comm, ticks, _) in procs.items():
        if pid in mine:
            continue
        base = prev.get(pid, (comm, 0, 0))[1] if prev_t is not None else 0
        rows.append((ticks - base, pid, comm))
    rows.sort(reverse=True)
    dt = (now - prev_t) if prev_t is not None else None
    out = []
    for d, pid, comm in rows[:n]:
        if d <= 0:
            break
        e: dict[str, Any] = {"pid": int(pid), "comm": comm, "cpu_s": round(d / hz, 2)}
        if dt:
            e["cpu_pct"] = round(100 * d / hz / dt, 1)
        out.append(e)
    return out


def snapshot(cpus: list[int] | None = None, src: Sources | None = None) -> dict[str, Any]:
    src = src or Sources()
    pols = policies(src)
    la = src.read("/proc/loadavg")
    up = src.read("/proc/uptime")
    khz = {}
    allk = []
    for p in pols:
        v = src.read(f"{p}/scaling_cur_freq")
        if v and v.isdigit():
            allk.append(int(v))
    for c in cpus or []:
        v = src.read(f"{SYS}/cpu{c}/cpufreq/scaling_cur_freq")
        khz[str(c)] = int(v) if v and v.isdigit() else unavailable(f"no cpu{c} scaling_cur_freq")
    if allk:
        khz["min"], khz["max"] = min(allk), max(allk)
    thr = [src.read(p) for p in src.glob(f"{SYS}/cpu*/thermal_throttle/*_count")]
    thr = [int(t) for t in thr if t and t.isdigit()]
    hp = {}
    for d in src.glob("/sys/kernel/mm/hugepages/hugepages-*kB"):
        v = src.read(f"{d}/free_hugepages")
        if v and v.isdigit():
            hp[d.rsplit("hugepages-", 1)[1]] = int(v)
    ac, _ = on_ac(src)

    def opt(v: object, reason: str) -> object:
        return unavailable(reason) if v is None or v == [] else v

    return {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "loadavg": opt([float(x) for x in la.split()[:3]] if la else None, "no /proc/loadavg"),
        "uptime_s": opt(float(up.split()[0]) if up else None, "no /proc/uptime"),
        "governor": opt(_set([src.read(f"{p}/scaling_governor") for p in pols]), "no cpufreq"),
        "boost": boost(src),
        "epp": opt(_set([src.read(f"{p}/energy_performance_preference") for p in pols]), "no EPP"),
        "thp": opt(bracketed(src.read("/sys/kernel/mm/transparent_hugepage/enabled")), "no THP"),
        "smt_control": opt(src.read(f"{SYS}/smt/control"), "no smt/control"),
        "on_ac": ac,
        "platform_profile": opt(src.read("/sys/firmware/acpi/platform_profile"), "no platform_profile"),
        "cpu_khz": khz,
        "temps_c": temps(src),
        "throttle": opt(sum(thr) if thr else None, "no thermal_throttle counters (Intel only)"),
        "hugepages_free": hp,
        "busy_procs": busy_procs(src),
    }


WATCH = ("governor", "boost", "epp", "thp", "smt_control", "on_ac", "platform_profile")


def drift(base: dict[str, Any], now: dict[str, Any], temp_limit_c: float = 95.0,
          hugepages_needed: dict[str, int] | None = None) -> list[str]:
    """Names of fields that changed in a way that matters."""
    out = [f"{k}-changed" for k in WATCH if base.get(k) != now.get(k)]
    la0, la1 = base.get("loadavg"), now.get("loadavg")
    if isinstance(la0, list) and isinstance(la1, list) and la1[0] - la0[0] > 1.0:
        out.append("load-rose")
    if any(t > temp_limit_c for t in (now.get("temps_c") or {}).values()):
        out.append("temp-high")
    t0, t1 = base.get("throttle"), now.get("throttle")
    if isinstance(t0, int) and isinstance(t1, int) and t1 > t0:
        out.append("throttled")
    for size, need in (hugepages_needed or {}).items():
        free = (now.get("hugepages_free") or {}).get(size, 0)
        if free is not None and free < need:
            out.append(f"hugepages-low-{size}")
    return out
