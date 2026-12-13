"""network: interfaces (driver, PCIe, rings, coalescing, channels, offloads, IRQ affinity), net sysctls.

Addresses are reduced to family + prefix length; MACs to the vendor OUI."""

import json
import re

from .. import redact
from ..sources import Sources, kv_lines, unavailable

SECTION = "network"
CATEGORY = "settings"
RULES = [("interfaces.*.driver", "hardware"), ("interfaces.*.pci", "hardware"), ("interfaces.*.mac_oui", "volatile"),
         ("interfaces.*.addresses", "volatile"), ("interfaces.*.operstate", "volatile"),
         ("interfaces.*.speed_mbps", "volatile"), ("interfaces.*.duplex", "volatile"),
         ("interfaces.*.pci.current_link_speed", "volatile"), ("interfaces.*.pci.current_link_width", "volatile")]
VIRTUAL = re.compile(r"^(veth|docker|br-|virbr|vnet|tap|tun|cni|flannel|cali)")
OFFLOADS = ["generic-receive-offload", "generic-segmentation-offload", "tcp-segmentation-offload",
            "large-receive-offload", "rx-checksumming", "tx-checksumming", "rx-udp-gro-forwarding"]
SYSCTLS = ["net/core/rmem_max", "net/core/wmem_max", "net/core/rmem_default", "net/core/wmem_default",
           "net/core/netdev_max_backlog", "net/core/busy_poll", "net/core/busy_read", "net/ipv4/udp_mem",
           "net/ipv4/tcp_rmem", "net/ipv4/tcp_wmem"]


def _ethtool_kv(text: str) -> dict:
    """ethtool -g / -c / -l: 'Pre-set maximums' keys get a max_ prefix."""
    out: dict = {}
    prefix = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or re.match(r".* parameters for \S+:$", s):
            continue
        low = s.lower()
        if low.startswith("pre-set maximums"):
            prefix = "max_"
            continue
        if low.startswith("current hardware settings"):
            prefix = ""
            continue
        if ":" in s:
            k, v = s.split(":", 1)
            v = v.strip()
            out[prefix + k.strip().lower().replace(" ", "_")] = int(v) if v.isdigit() else v
    return out


def ethtool(src: Sources, ifname: str) -> dict:
    d: dict = {}
    for flag, key in (("-i", "driver"), ("-g", "rings"), ("-c", "coalesce"), ("-l", "channels"), ("-k", "offloads")):
        out, why = src.run(["ethtool", flag, ifname], ips=True)
        if out is None:
            d[key] = unavailable(why)
            continue
        if key == "driver":
            kv = kv_lines(out)
            d[key] = {k: kv.get(k, unavailable(f"no {k}")) for k in ("driver", "version", "firmware-version", "bus-info")}
        elif key == "offloads":
            kv = kv_lines(out)
            d[key] = {k: kv[k].split()[0] for k in OFFLOADS if k in kv}
        else:
            d[key] = _ethtool_kv(out)
    return d


def irqs(src: Sources, names: list[str]) -> dict:
    out = {}
    txt = src.read("/proc/interrupts") or ""
    for line in txt.splitlines()[1:]:
        if any(n and n in line for n in names):
            irq = line.split(":", 1)[0].strip()
            if irq.isdigit():
                label = line.split()[-1]
                out[f"{irq} {label}"] = src.get(f"/proc/irq/{irq}/smp_affinity_list")
    return out


def collect(src: Sources, include_virtual: bool = False) -> dict:
    out, why = src.run(["ip", "-j", "-d", "link"], ips=True)
    links = []
    if out:
        try:
            links = json.loads(out)
        except json.JSONDecodeError:
            links = []
    addrs: dict[str, list] = {}
    aout, _ = src.run(["ip", "-j", "addr"], ips=True)
    if aout:
        try:
            for a in json.loads(aout):
                addrs[a["ifname"]] = [{"family": x.get("family"), "prefixlen": x.get("prefixlen")}
                                      for x in a.get("addr_info", [])]
        except (json.JSONDecodeError, KeyError):
            pass
    if not links:
        names = [p.rsplit("/", 1)[1] for p in src.glob("/sys/class/net/*")]
        if not names:
            return unavailable(why or "no interfaces")
        links = [{"ifname": n} for n in names]
    ifs: dict = {}
    for ln in links:
        name = ln.get("ifname")
        if not name:
            continue
        base = f"/sys/class/net/{name}"
        kind = (ln.get("linkinfo") or {}).get("info_kind")
        if name == "lo":
            ifs[name] = {"mtu": ln.get("mtu", src.get_int(f"{base}/mtu"))}
            continue
        if not include_virtual and (VIRTUAL.match(name) or kind in ("veth", "bridge", "tun")):
            continue
        e: dict = {"mtu": ln.get("mtu", src.get_int(f"{base}/mtu")), "kind": kind or "physical-or-plain",
                   "operstate": ln.get("operstate", src.get(f"{base}/operstate"))}
        if ln.get("master"):
            e["master"] = ln["master"]
        mac = ln.get("address") or src.read(f"{base}/address")
        if mac:
            e["mac_oui"] = redact.mac(mac)
        e["addresses"] = {"count": len(addrs.get(name, [])), "families": sorted(
            {f"{a['family']}/{a['prefixlen']}" for a in addrs.get(name, [])})}
        if kind == "bond":
            e["bond"] = {"mode": src.get(f"{base}/bonding/mode"), "slaves": src.get(f"{base}/bonding/slaves")}
        e["queues"] = {"rx": len(src.glob(f"{base}/queues/rx-*")), "tx": len(src.glob(f"{base}/queues/tx-*"))}
        physical = src.exists(f"{base}/device")
        e["physical"] = physical
        if physical:
            sp = src.read(f"{base}/speed")
            e["speed_mbps"] = int(sp) if sp and sp.lstrip("-").isdigit() and int(sp) > 0 else unavailable("link down")
            e["duplex"] = src.get(f"{base}/duplex")
            link = src.readlink(f"{base}/device")
            pci = link.rsplit("/", 1)[1] if link else None
            dev = f"{base}/device"
            e["pci"] = {"address": pci or unavailable("device is not a link")}
            for f in ("current_link_speed", "current_link_width", "max_link_speed", "max_link_width"):
                v = src.read(f"{dev}/{f}")
                if v is not None:
                    e["pci"][f] = v
            e.update(ethtool(src, name))
            e["irqs"] = irqs(src, [name, pci or ""])
        ifs[name] = e
    d = {"interfaces": ifs}
    d["sysctls"] = {s.replace("/", "."): src.get(f"/proc/sys/{s}") for s in SYSCTLS}
    return d
