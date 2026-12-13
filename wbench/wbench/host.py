"""Host facts (host.json). Missing permission is recorded, never an error."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import platform
import re
import resource
import shutil
import subprocess
from pathlib import Path
from typing import Any

SYS_CPU = Path("/sys/devices/system/cpu")


def _read(path: str | Path) -> str | dict:
    try:
        return Path(path).read_text().strip()
    except OSError as e:
        return {"unavailable": f"{e.strerror}: {path}"}


def _run(cmd: list[str], timeout: float = 20) -> str | dict:
    if not shutil.which(cmd[0]) and not Path(cmd[0]).exists():
        return {"unavailable": f"{cmd[0]} not found"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"unavailable": str(e)}
    return (r.stdout + r.stderr).strip()


def _first_line(v: str | dict) -> str | dict:
    return v.splitlines()[0] if isinstance(v, str) and v else v


def parse_cpulist(s: str) -> list[int]:
    out: list[int] = []
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def cpu_info() -> dict[str, Any]:
    txt = _read("/proc/cpuinfo")
    if isinstance(txt, dict):
        return txt
    first = txt.split("\n\n")[0]
    kv = {}
    for line in first.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv[k.strip()] = v.strip()
    flags = set(kv.get("flags", "").split())
    want = ["avx2", "avx512f", "avx512bw", "avx512vl", "erms", "fsrm", "clwb", "movdiri", "movdir64b", "constant_tsc", "nonstop_tsc"]
    return {
        "model": kv.get("model name"),
        "vendor": kv.get("vendor_id"),
        "family": kv.get("cpu family"),
        "model_id": kv.get("model"),
        "microcode": kv.get("microcode"),
        "flags": {f: f in flags for f in want},
        "logical_cpus": os.cpu_count(),
    }


def topology() -> dict[str, Any]:
    cpus = sorted(int(p.name[3:]) for p in SYS_CPU.glob("cpu[0-9]*"))
    l3_groups: dict[str, list[int]] = {}
    siblings: dict[int, list[int]] = {}
    for c in cpus:
        sib = _read(SYS_CPU / f"cpu{c}/topology/thread_siblings_list")
        if isinstance(sib, str):
            siblings[c] = parse_cpulist(sib)
        for idx in glob.glob(str(SYS_CPU / f"cpu{c}/cache/index*")):
            if _read(f"{idx}/level") == "3":
                sh = _read(f"{idx}/shared_cpu_list")
                if isinstance(sh, str):
                    l3_groups.setdefault(sh, parse_cpulist(sh))
    numa = {}
    for n in sorted(glob.glob("/sys/devices/system/node/node[0-9]*")):
        cl = _read(f"{n}/cpulist")
        numa[Path(n).name] = cl
    groups = sorted(l3_groups.values(), key=lambda g: g[0])
    return {"cpus": cpus, "l3_groups": groups, "smt_siblings": {str(k): v for k, v in siblings.items()}, "numa": numa}


def caches() -> list[dict[str, Any]]:
    out = []
    for idx in sorted(glob.glob(str(SYS_CPU / "cpu0/cache/index*"))):
        out.append(
            {
                "level": _read(f"{idx}/level"),
                "type": _read(f"{idx}/type"),
                "size": _read(f"{idx}/size"),
                "line_size": _read(f"{idx}/coherency_line_size"),
                "ways": _read(f"{idx}/ways_of_associativity"),
                "shared_cpu_list": _read(f"{idx}/shared_cpu_list"),
            }
        )
    return out


def frequency() -> dict[str, Any]:
    cf = SYS_CPU / "cpu0/cpufreq"
    return {
        "driver": _read(cf / "scaling_driver"),
        "governor": _read(cf / "scaling_governor"),
        "epp": _read(cf / "energy_performance_preference"),
        "boost": _read(SYS_CPU / "cpufreq/boost"),
        "amd_pstate_status": _read(SYS_CPU / "amd_pstate/status"),
        "max_khz": _read(cf / "cpuinfo_max_freq"),
    }


def meminfo() -> dict[str, int]:
    out = {}
    txt = _read("/proc/meminfo")
    if isinstance(txt, str):
        for line in txt.splitlines():
            k, v = line.split(":", 1)
            out[k] = int(v.split()[0])
    return out


def mounts() -> list[dict[str, str]]:
    out = []
    txt = _read("/proc/mounts")
    if isinstance(txt, str):
        for line in txt.splitlines():
            dev, d, typ, opts, *_ = line.split()
            out.append({"device": dev, "dir": d, "type": typ, "options": opts})
    return out


def hugetlbfs_mounts() -> list[dict[str, Any]]:
    out = []
    for m in mounts():
        if m["type"] != "hugetlbfs":
            continue
        ps = re.search(r"pagesize=(\w+)", m["options"])
        size = ps.group(1) if ps else "2M"
        size = {"1024M": "1G"}.get(size, size)
        out.append({"dir": m["dir"], "pagesize": size, "options": m["options"], "writable": os.access(m["dir"], os.W_OK)})
    return out


def find_hugetlbfs(pagesize: str, configured: str = "auto") -> str | None:
    if configured and configured != "auto":
        return configured
    for m in hugetlbfs_mounts():
        if m["pagesize"].upper() == pagesize.upper() and m["writable"]:
            return m["dir"]
    return None


def memory() -> dict[str, Any]:
    mi = meminfo()
    hp = {}
    for d in glob.glob("/sys/kernel/mm/hugepages/hugepages-*"):
        name = Path(d).name.removeprefix("hugepages-")
        hp[name] = {
            "nr": int(_read(f"{d}/nr_hugepages") or 0),
            "free": int(_read(f"{d}/free_hugepages") or 0),
        }
    thp = Path("/sys/kernel/mm/transparent_hugepage")
    shm = [m for m in mounts() if m["dir"] == "/dev/shm"]
    rl = resource.getrlimit(resource.RLIMIT_MEMLOCK)[0]
    return {
        "MemTotal_kB": mi.get("MemTotal"),
        "hugepages": hp,
        "thp_enabled": _read(thp / "enabled"),
        "thp_defrag": _read(thp / "defrag"),
        "thp_shmem_enabled": _read(thp / "shmem_enabled"),
        "dev_shm_options": shm[0]["options"] if shm else {"unavailable": "no /dev/shm mount"},
        "hugetlbfs": hugetlbfs_mounts(),
        "hugetlb_shm_group": _read("/proc/sys/vm/hugetlb_shm_group"),
        "user_gids": os.getgroups() + [os.getgid()],
        "memlock_bytes": None if rl == resource.RLIM_INFINITY else rl,
    }


def kernel() -> dict[str, Any]:
    vul = {Path(p).name: _read(p) for p in sorted(glob.glob(str(SYS_CPU / "vulnerabilities/*")))}
    return {
        "release": platform.release(),
        "cmdline": _read("/proc/cmdline"),
        "perf_event_paranoid": _read("/proc/sys/kernel/perf_event_paranoid"),
        "nmi_watchdog": _read("/proc/sys/kernel/nmi_watchdog"),
        "rdpmc": _read("/sys/bus/event_source/devices/cpu/rdpmc"),
        "tracefs_readable": os.access("/sys/kernel/tracing/events/syscalls", os.R_OK),
        "mitigations": vul,
    }


def interpreter(binary: str) -> str | None:
    out = _run(["readelf", "-p", ".interp", binary])
    if isinstance(out, str):
        m = re.search(r"\]\s+(/\S+)", out)
        if m:
            return m.group(1)
    return None


def glibc(binary: str | None) -> dict[str, Any]:
    """glibc of the benchmark binary (its ELF interpreter) and its tunables."""
    interp = interpreter(binary) if binary else None
    out: dict[str, Any] = {"interpreter": interp, "GLIBC_TUNABLES": os.environ.get("GLIBC_TUNABLES")}
    if interp:
        tun = _run([interp, "--list-tunables"])
        if isinstance(tun, str):
            t = {}
            for line in tun.splitlines():
                m = re.match(r"^(glibc\.\S+):\s*(\S+)", line)
                if m:
                    t[m.group(1)] = m.group(2)
            out["tunables"] = t
            out["x86_non_temporal_threshold"] = t.get("glibc.cpu.x86_non_temporal_threshold")
            out["x86_rep_stosb_threshold"] = t.get("glibc.cpu.x86_rep_stosb_threshold")
            out["x86_rep_movsb_threshold"] = t.get("glibc.cpu.x86_rep_movsb_threshold")
        else:
            out["tunables"] = tun
        ver = _run([interp, "--version"])
        out["version"] = ver.splitlines()[0] if isinstance(ver, str) else ver
    return out


def temps() -> dict[str, float]:
    """CPU temperatures (degC) from hwmon: k10temp / coretemp."""
    out = {}
    for hw in glob.glob("/sys/class/hwmon/hwmon*"):
        name = _read(f"{hw}/name")
        if name not in ("k10temp", "coretemp", "zenpower"):
            continue
        for t in glob.glob(f"{hw}/temp*_input"):
            label = _read(t.replace("_input", "_label"))
            label = label if isinstance(label, str) else Path(t).name
            try:
                out[f"{name}.{label}"] = int(Path(t).read_text()) / 1000
            except (OSError, ValueError):
                pass
    return out


def cpu_mhz(cpu: int) -> float | None:
    v = _read(SYS_CPU / f"cpu{cpu}/cpufreq/scaling_cur_freq")
    return int(v) / 1000 if isinstance(v, str) and v.isdigit() else None


# ---------------------------------------------------------------- perf events

AMD_EVENTS = {"llc_miss": "ls_any_fills_from_sys.dram_io_all", "dtlb_miss": "ls_l1_d_tlb_miss.all"}


def resolve_perf_event(name: str) -> dict[str, Any] | None:
    """perf event name -> {type, config} via `perf stat -vv` (never assume a name exists)."""
    out = _run(["perf", "stat", "-vv", "-e", name, "--", "true"])
    if not isinstance(out, str):
        return None
    t = re.search(r"^\s*type\s+(\d+)", out, re.M)
    c = re.search(r"^\s*config\s+(0x[0-9a-f]+|\d+)", out, re.M)
    if not t or not c:
        return None
    return {"name": name, "type": int(t.group(1)), "config": int(c.group(1), 0)}


def perf_events(vendor: str | None) -> dict[str, Any]:
    """Counter slots that need host-specific events (AMD: raw Zen events)."""
    out: dict[str, Any] = {}
    if vendor == "AuthenticAMD":
        for slot, name in AMD_EVENTS.items():
            out[slot] = resolve_perf_event(name) or {"unavailable": f"perf does not know {name}"}
    return out


def events_arg(ev: dict[str, Any]) -> str:
    """host perf_events -> wbench-core --events value."""
    items = []
    for slot, e in ev.items():
        if isinstance(e, dict) and "type" in e:
            items.append(f"{slot}={e['type']}:{e['config']:#x}:{e['name']}")
    return ",".join(items)


# ---------------------------------------------------------------- cpu choice


def pick_cpu(topo: dict[str, Any], cpu: str | int = "auto", reserve: list[int] | None = None) -> dict[str, Any]:
    """auto: the second physical core (first hw thread) of the first L3 group,
    never a reserved CPU or its SMT sibling."""
    reserve = reserve or []
    sib = {int(k): v for k, v in topo["smt_siblings"].items()}
    banned = set(reserve)
    for r in reserve:
        banned.update(sib.get(r, []))
    groups = topo["l3_groups"] or [topo["cpus"]]
    if cpu != "auto":
        c = int(cpu)
        grp = next((i for i, g in enumerate(groups) if c in g), None)
        return {"cpu": c, "l3_group": grp, "siblings": sib.get(c, [c]), "how": "explicit"}
    for gi, g in enumerate(groups):
        cores = []
        seen = set()
        for c in g:
            first = min(sib.get(c, [c]))
            if first not in seen:
                seen.add(first)
                cores.append(first)
        free = [c for c in cores if c not in banned and not (set(sib.get(c, [c])) & banned)]
        if len(free) >= 2:
            return {"cpu": free[1], "l3_group": gi, "l3_cpus": g, "siblings": sib.get(free[1], []), "how": "auto"}
        if free:
            return {"cpu": free[0], "l3_group": gi, "l3_cpus": g, "siblings": sib.get(free[0], []), "how": "auto"}
    return {"cpu": 0, "l3_group": 0, "how": "fallback"}


# ---------------------------------------------------------------- all facts


def core_version(binary: str) -> dict[str, Any]:
    out = _run([binary, "--version"])
    if isinstance(out, str):
        try:
            return json.loads(out.splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return {"unavailable": out[:200]}
    return out


def collect(binary: str | None = None, host_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    host_cfg = host_cfg or {}
    cpu = cpu_info()
    topo = topology()
    facts: dict[str, Any] = {
        "hostname": platform.node(),
        "cpu": cpu,
        "topology": topo,
        "caches": caches(),
        "frequency": frequency(),
        "memory": memory(),
        "kernel": kernel(),
        "glibc": glibc(binary),
        "tools": {"perf": _run(["perf", "--version"]), "strace": _first_line(_run(["strace", "-V"]))},
        "build": core_version(binary) if binary else {"unavailable": "no binary"},
        "perf_events": perf_events(cpu.get("vendor")),
    }
    facts["hash"] = host_hash(facts)
    facts["writer"] = pick_cpu(topo, host_cfg.get("cpu", "auto"), host_cfg.get("reserve_cpus", []))
    facts["temps"] = temps()
    return facts


def host_hash(facts: dict[str, Any]) -> str:
    """Hash of the facts that change results (not temps / free pages / hostname)."""
    keep = {k: facts.get(k) for k in ("cpu", "topology", "caches", "frequency", "kernel", "glibc", "build")}
    mem = dict(facts.get("memory", {}))
    mem["hugepages"] = {k: v.get("nr") for k, v in mem.get("hugepages", {}).items()}
    keep["memory"] = mem
    canon = json.dumps(keep, sort_keys=True, default=str)
    return hashlib.sha256(canon.encode()).hexdigest()[:12]


def warnings(facts: dict[str, Any]) -> list[str]:
    """Noisy or limiting settings, each with the fix."""
    w = []
    f = facts["frequency"]
    if f.get("governor") != "performance":
        w.append(f"governor is {f.get('governor')!r}, not 'performance': cpupower frequency-set -g performance")
    m = facts["memory"]
    hp2 = m["hugepages"].get("2048kB", {})
    if hp2.get("nr", 0) < 512:
        w.append('fewer than 512 x 2 MiB huge pages: boot.kernel.sysctl."vm.nr_hugepages" = 520;')
    hp1 = m["hugepages"].get("1048576kB", {})
    if hp1.get("nr", 0) < 1:
        w.append('no 1 GiB huge page: boot.kernelParams = [ "hugepagesz=1G" "hugepages=1" ]; (reboot)')
    for ps in ("2M", "1G"):
        if not find_hugetlbfs(ps):
            w.append(f'no writable hugetlbfs mount with pagesize={ps}: fileSystems."/mnt/hugepages-{ps}" (mode=1777)')
    if isinstance(m["thp_shmem_enabled"], str) and re.search(r"\[(never|deny)\]", m["thp_shmem_enabled"]):
        w.append("shmem THP is off: echo advise > /sys/kernel/mm/transparent_hugepage/shmem_enabled")
    gid_ok = str(m["hugetlb_shm_group"]) in {str(g) for g in m["user_gids"]}
    if not gid_ok and (m["memlock_bytes"] is not None and m["memlock_bytes"] < (1 << 30)):
        w.append('SysV SHM_HUGETLB not allowed: boot.kernel.sysctl."vm.hugetlb_shm_group" = <your gid>;')
    if m["memlock_bytes"] is not None and m["memlock_bytes"] < (1 << 30):
        w.append(f"memlock limit {m['memlock_bytes']} B < 1 GiB (prefault: mlock skips): security.pam.loginLimits memlock unlimited; re-login")
    par = facts["kernel"]["perf_event_paranoid"]
    if isinstance(par, str) and int(par) > -1:
        w.append(f'perf_event_paranoid = {par}: no syscall tracepoints; boot.kernel.sysctl."kernel.perf_event_paranoid" = -1;')
    if facts["kernel"].get("rdpmc") not in ("1", "2"):
        w.append("rdpmc disabled: block counters fall back to read() syscalls")
    return w
