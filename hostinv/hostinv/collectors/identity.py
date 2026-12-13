"""identity: DMI names, virtualisation, hostname. Serials / UUIDs are never read."""

import socket

from ..sources import Sources, unavailable

SECTION = "identity"
CATEGORY = "hardware"
RULES = [("bios_vendor", "platform"), ("bios_version", "platform"), ("bios_date", "platform"),
         ("hostname", "volatile")]
DMI = ["sys_vendor", "product_name", "product_version", "board_vendor", "board_name", "bios_vendor",
       "bios_version", "bios_date", "chassis_type"]


def collect(src: Sources) -> dict:
    d = {f: src.get(f"/sys/class/dmi/id/{f}") for f in DMI}
    out, why = src.run(["systemd-detect-virt"], ok_codes=(0, 1))
    if out is not None and out.strip():
        d["virtualization"] = out.strip()
    else:
        cpuinfo = src.read("/proc/cpuinfo") or ""
        flags = next((ln.split(":", 1)[1].split() for ln in cpuinfo.splitlines() if ln.startswith("flags")), None)
        if flags is None:
            d["virtualization"] = unavailable(why or "no cpuinfo flags")
        else:
            d["virtualization"] = "unknown-hypervisor" if "hypervisor" in flags else "none"
    d["hostname"] = src.fact("hostname", socket.gethostname)
    return d
