"""Collector registry. A collector is collect(src) -> dict, with a section name, a
default hash category and rules [(path pattern, category)] for leaves that differ."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..sources import Sources

BUILTIN = ["identity", "os", "cpu", "topology", "caches", "frequency", "power", "memory", "dimms", "kernel",
           "security", "network", "time", "software"]


@dataclass
class Collector:
    section: str
    fn: Callable[[Sources], dict[str, Any]]
    category: str
    rules: list[tuple[str, str]] = field(default_factory=list)


_registry: dict[str, Collector] = {}


def register(section: str, fn: Callable[..., dict[str, Any]], category: str = "software",
             rules: list[tuple[str, str]] | None = None) -> None:
    """Add a consumer collector (e.g. a benchmark binary's build info).

    fn takes the Sources object, or nothing."""
    import inspect

    takes_src = len(inspect.signature(fn).parameters) > 0
    _registry[section] = Collector(section, fn if takes_src else (lambda src, f=fn: f()), category, rules or [])


def unregister(section: str) -> None:
    _registry.pop(section, None)


def collectors() -> list[Collector]:
    out = []
    for name in BUILTIN:
        m = importlib.import_module(f".{name}", __name__)
        out.append(Collector(m.SECTION, m.collect, m.CATEGORY, list(getattr(m, "RULES", []))))
    return out + list(_registry.values())
