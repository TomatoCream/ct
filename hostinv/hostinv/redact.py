"""Privacy: inventories get committed to git.

- MAC addresses -> vendor OUI + xx:xx:xx.
- IP addresses of non-loopback interfaces: dropped from JSON; scrubbed in raw text
  of network commands.
- DMI / DIMM serials, UUIDs, asset tags: never read; scrubbed from raw text.
- Wi-Fi SSIDs and environment variables: never read (except an allow-list).
"""

from __future__ import annotations

import re
from typing import Any

MAC = re.compile(r"\b([0-9a-fA-F]{2}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})(?::[0-9a-fA-F]{2}){3}\b")
SECRET_LINE = re.compile(r"^(\s*(?:Serial Number|UUID|Asset Tag|Part Serial|Product Serial)\s*:).*$", re.M | re.I)
IPV4 = re.compile(r"\b(?!127\.)(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6 = re.compile(r"(?<![0-9A-Za-z:])(?:[0-9a-fA-F]{1,4}:){1,7}:?(?:[0-9a-fA-F]{1,4})?(?::[0-9a-fA-F]{1,4})*(?![0-9A-Za-z:])")
MAC_IFNAME = re.compile(r"\b(wlx|enx)([0-9a-fA-F]{6})[0-9a-fA-F]{6}\b")  # interface names made from the MAC
SECRET_KEYS = {"serial", "serial_number", "uuid", "asset_tag", "product_serial", "board_serial", "product_uuid"}


def mac(s: str) -> str:
    s = MAC.sub(lambda m: f"{m.group(1)}:{m.group(2)}:{m.group(3)}:xx:xx:xx".lower(), s)
    return MAC_IFNAME.sub(lambda m: f"{m.group(1)}{m.group(2).lower()}xxxxxx", s)


def _ipv6(m: re.Match[str]) -> str:
    t = m.group(0)
    # only real addresses: "::" inside, or 8 groups (times like 10:00:00 are left alone)
    if t in ("::1", "::") or not ("::" in t or t.count(":") == 7):
        return t
    if t.lower().startswith("xx"):
        return t
    return "<ipv6>"


def text(s: str, ips: bool = False) -> str:
    """Scrub raw command output / file text."""
    s = SECRET_LINE.sub(r"\1 <redacted>", s)
    s = mac(s)
    if ips:
        s = IPV4.sub("<ipv4>", s)
        s = IPV6.sub(_ipv6, s)
    return s


def obj(o: Any) -> Any:
    """Scrub parsed JSON: MACs in strings, secret-named keys dropped."""
    if isinstance(o, dict):
        return {mac(k): obj(v) for k, v in o.items() if k.lower() not in SECRET_KEYS}
    if isinstance(o, list):
        return [obj(v) for v in o]
    if isinstance(o, str):
        return mac(o)
    return o
