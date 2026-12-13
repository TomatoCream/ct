"""Histogram CSVs from ct-core (low_ns,high_ns,count): merge by adding counts, quantiles.

Same convention as src/ring/hist.hpp: a quantile is the midpoint of the bucket holding
the ceil(q * n)-th value, clamped to the bucket range of the recorded values.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path

Buckets = dict[tuple[int, int], int]


def read(path: str | Path) -> Buckets:
    out: Buckets = {}
    p = Path(path)
    if not p.exists():
        return out
    for line in p.read_text().splitlines()[1:]:
        if not line:
            continue
        lo, hi, n = line.split(",")
        out[(int(lo), int(hi))] = out.get((int(lo), int(hi)), 0) + int(n)
    return out


def merge(hists: Iterable[Buckets]) -> Buckets:
    out: Buckets = {}
    for h in hists:
        for k, n in h.items():
            out[k] = out.get(k, 0) + n
    return out


def write(h: Buckets, path: str | Path) -> None:
    lines = ["low_ns,high_ns,count"] + [f"{lo},{hi},{n}" for (lo, hi), n in sorted(h.items()) if n]
    Path(path).write_text("\n".join(lines) + "\n")


def count(h: Buckets) -> int:
    return sum(h.values())


def quantile(h: Buckets, q: float) -> float | None:
    n = count(h)
    if not n:
        return None
    rank = max(1, min(n, math.ceil(q * n)))
    acc = 0
    for (lo, hi), c in sorted(h.items()):
        acc += c
        if acc >= rank:
            return (lo + hi) / 2
    return None


def mean(h: Buckets) -> float | None:
    n = count(h)
    return sum((lo + hi) / 2 * c for (lo, hi), c in h.items()) / n if n else None


def max_value(h: Buckets) -> float | None:
    keys = [k for k, c in h.items() if c]
    return float(max(keys)[1]) if keys else None


def summary(h: Buckets, prefix: str, qs: Iterable[str]) -> dict[str, float | None]:
    """{prefix_p50: .., prefix_max: .., prefix_count: ..} for names in qs (count, mean, p50, ..., max)."""
    out: dict[str, float | None] = {}
    for name in qs:
        if name == "count":
            out[f"{prefix}_count"] = count(h)
        elif name == "mean":
            out[f"{prefix}_mean"] = mean(h)
        elif name == "max":
            out[f"{prefix}_max"] = max_value(h)
        else:
            digits = name[1:]
            q = int(digits) / 10 ** len(digits)
            out[f"{prefix}_{name}"] = quantile(h, q)
    return out
