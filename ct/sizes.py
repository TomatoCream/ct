"""Sizes in YAML and tables: 64, 4k, 64k, 1g <-> bytes."""

from __future__ import annotations

import re
from typing import Any

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmg]?)(?:i?b)?\s*$", re.I)
_MUL = {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}


def parse_size(v: Any) -> int:
    """64 -> 64, '4k' -> 4096, '64k', '1.5m', '1g'."""
    if isinstance(v, bool):
        raise ValueError(f"not a size: {v!r}")
    if isinstance(v, int):
        return v
    m = _SIZE_RE.match(str(v))
    if not m:
        raise ValueError(f"not a size: {v!r} (use e.g. 64, 4k, 64k, 1g)")
    return int(float(m.group(1)) * _MUL[m.group(2).lower()])


def fmt_size(n: int | None) -> str:
    if n is None:
        return "-"
    n = int(n)
    for suf, mul in (("g", 1 << 30), ("m", 1 << 20), ("k", 1 << 10)):
        if n >= mul and n % mul == 0:
            return f"{n // mul}{suf}"
    for suf, mul in (("g", 1 << 30), ("m", 1 << 20), ("k", 1 << 10)):
        if n >= mul and (2 * n) % mul == 0:
            return f"{n / mul:g}{suf}"
    return str(n)
