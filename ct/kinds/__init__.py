"""Test-kind registry. Adding a kind: write ct/kinds/<name>.py with KIND = <Kind subclass>(),
add it here, and add `run_<name>` to src/main.cpp. Nothing else changes."""

from __future__ import annotations

from .base import COMMON_DEFAULTS, CommonParams, Kind
from .c2c import KIND as C2C
from .latency import KIND as LATENCY
from .ring import KIND as RING
from .write import KIND as WRITE

KINDS: dict[str, Kind] = {k.name: k for k in (WRITE, LATENCY, RING, C2C)}


def get(name: str | None) -> Kind:
    if name not in KINDS:
        raise KeyError(f"unknown test {name!r}; one of: {', '.join(KINDS)}")
    return KINDS[name]


__all__ = ["COMMON_DEFAULTS", "CommonParams", "KINDS", "Kind", "get"]
