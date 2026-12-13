"""dimms: dmidecode -t memory (root): sudo -n, else the file `hostinv dimms` saved once, else EDAC."""

import re
import time

from .. import redact
from ..sources import Sources, parse_size, unavailable
from .memory import meminfo

SECTION = "dimms"
CATEGORY = "hardware"
RULES = [("source", "volatile"), ("stale_warning", "volatile")]
HOW = "dmidecode needs root; run `hostinv dimms` once"
KEEP = {"Locator": "locator", "Bank Locator": "bank_locator", "Type": "type", "Rank": "rank",
        "Data Width": "data_width", "Manufacturer": "manufacturer", "Part Number": "part_number"}


def saved_path(src: Sources, host: str) -> str:
    return str(src.data_dir / f"{host}.dmidecode.txt")


def _mts(v: str | None) -> object:
    if not v:
        return None
    m = re.match(r"(\d+)\s*(MT/s|MHz)", v)
    return int(m.group(1)) if m else None


def parse(text: str) -> list[dict]:
    out = []
    for block in re.split(r"\n(?=Handle )", text):
        if "Memory Device" not in block:
            continue
        kv = {}
        for line in block.splitlines():
            m = re.match(r"^\t([^\t:][^:]*):\s*(.*)$", line)
            if m:
                kv[m.group(1).strip()] = m.group(2).strip()
        size = kv.get("Size", "")
        if not size or "No Module" in size:
            continue
        e: dict = {v: kv[k] for k, v in KEEP.items() if k in kv}
        e["size_bytes"] = parse_size(size.replace(" ", "")) or size
        e["speed_mt_s"] = _mts(kv.get("Speed"))
        e["configured_speed_mt_s"] = _mts(kv.get("Configured Memory Speed") or kv.get("Configured Clock Speed"))
        out.append(e)
    return out


def edac(src: Sources) -> object:
    dimms = []
    for d in src.glob("/sys/devices/system/edac/mc/mc*/dimm*"):
        size = src.read(f"{d}/size")
        dimms.append({"label": src.get(f"{d}/dimm_label"), "type": src.get(f"{d}/dimm_mem_type"),
                      "size_bytes": int(size) << 20 if size and size.isdigit() else unavailable(src.why(f"{d}/size"))})
    return dimms or None


def collect(src: Sources) -> dict:
    import socket

    host = src.fact("hostname", socket.gethostname)
    text, source = None, None
    if src.sudo:
        out, _ = src.run(["sudo", "-n", "dmidecode", "-t", "memory"], timeout=5, keep_raw=False)
        if out:
            text, source = out, "sudo"
    warn = None
    if text is None:
        p = saved_path(src, host if isinstance(host, str) else "host")
        fp = src.data_dir / p.rsplit("/", 1)[1]
        if fp.exists():
            text = fp.read_text()
            mtime = fp.stat().st_mtime
            source = f"saved file {p} ({time.strftime('%Y-%m-%d', time.localtime(mtime))})"
            m = re.search(r"MemTotal_bytes=(\d+)", text.splitlines()[0] if text else "")
            up = src.read("/proc/uptime")
            boot = time.time() - float(up.split()[0]) if up else None
            now_total = meminfo(src).get("MemTotal")
            if m and boot and mtime < boot and now_total and int(m.group(1)) != now_total:
                warn = "saved DIMM file is older than the last boot and MemTotal changed: run `hostinv dimms` again"
    if text is None:
        e = edac(src)
        if e:
            return {"source": "edac", "dimms": e}
        return unavailable(HOW)
    src.raw["dmidecode-memory.txt"] = (redact.text(text), False)
    dimms = parse(text)
    d: dict = {"source": source, "dimms": dimms}
    if dimms:
        d["total_bytes"] = sum(x["size_bytes"] for x in dimms if isinstance(x["size_bytes"], int))
        d["channels_populated"] = len(dimms)
        speeds = [x["configured_speed_mt_s"] or x["speed_mt_s"] for x in dimms if
                  x["configured_speed_mt_s"] or x["speed_mt_s"]]
        d["speed_mt_s"] = min(speeds) if speeds else unavailable("no speed in dmidecode")
        d["mixed"] = len({(x.get("part_number"), x["size_bytes"]) for x in dimms}) > 1
    if warn:
        d["stale_warning"] = warn
    return d
