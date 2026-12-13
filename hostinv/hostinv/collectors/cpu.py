"""cpu: lscpu (minus moving fields), cpuinfo of the first CPU, derived flags."""

import json

from ..sources import Sources, unavailable

SECTION = "cpu"
CATEGORY = "hardware"
RULES = [("microcode", "platform"), ("lscpu.Vulnerability", "platform")]
MOVING = {"CPU(s) scaling MHz", "CPU MHz", "BogoMIPS"}
DERIVED = ["avx2", "avx512f", "erms", "fsrm", "constant_tsc", "nonstop_tsc", "rdtscp", "hypervisor"]


def _flatten(items: list, out: dict) -> None:
    for it in items:
        k = it.get("field", "").rstrip(":").strip()
        if k and k not in MOVING and not k.startswith("Vulnerability"):
            out[k] = it.get("data")
        _flatten(it.get("children", []) or [], out)


def lscpu(src: Sources) -> dict:
    out, why = src.run(["lscpu", "-J"])
    if out is None:
        return unavailable(why)
    try:
        items = json.loads(out)["lscpu"]
    except (json.JSONDecodeError, KeyError):
        return unavailable("lscpu -J: unexpected output")
    d: dict = {}
    _flatten(items, d)
    return d


def first_cpu(src: Sources) -> dict:
    txt = src.read("/proc/cpuinfo")
    if txt is None:
        return {"unavailable": src.why("/proc/cpuinfo")}
    block = txt.split("\n\n")[0]
    kv = {}
    for line in block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv[k.strip()] = v.strip()
    return kv


def collect(src: Sources) -> dict:
    kv = first_cpu(src)
    d: dict = {"lscpu": lscpu(src)}
    if "unavailable" in kv:
        d["cpuinfo"] = kv
        return d
    flags = sorted(set((kv.get("flags") or kv.get("Features") or "").split()))
    model = kv.get("model name") or kv.get("Processor") or (
        f"{kv['CPU implementer']}/{kv.get('CPU part')}" if "CPU implementer" in kv else None)
    d["model_name"] = model or unavailable("no model name in cpuinfo")
    d["vendor"] = kv.get("vendor_id") or kv.get("CPU implementer") or unavailable("no vendor in cpuinfo")
    for k, key in (("family", "cpu family"), ("model", "model"), ("stepping", "stepping")):
        v = kv.get(key)
        d[k] = int(v) if v and v.isdigit() else (v if v else unavailable(f"no {key!r} in cpuinfo"))
    d["microcode"] = kv.get("microcode", unavailable("no microcode in cpuinfo"))
    d["flags"] = flags
    fs = set(flags)
    for f in DERIVED:
        d[f] = f in fs
    d["invariant_tsc"] = "constant_tsc" in fs and "nonstop_tsc" in fs
    for f in ("online", "offline", "possible", "present"):
        d[f] = src.get(f"/sys/devices/system/cpu/{f}")
    return d
