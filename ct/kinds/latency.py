"""Test kind "latency": ns per dependent load, pointer chasing through a buffer.

A random cycle through buffer_size / 64 lines; each load's address comes from
the previous load, so the time per hop is the full round trip to wherever the
buffer lives (L1, L2, L3 or DRAM). C++: src/latency/. Spec: plans/000_cache_latency_benchmark.org.
"""

from __future__ import annotations

from typing import Any

from .base import Kind, Strict, med, size_validator

PAGE_BYTES = {"2m": 2 << 20}


class LatencyParams(Strict):
    buffer_size: int | None = None
    hops: int | None = None

    v_sizes = size_validator("buffer_size", "hops")


def _per(rep: dict[str, Any], key: str) -> float | None:
    v = rep.get(key)
    return v / rep["hops"] if v is not None and rep.get("hops") else None


class Latency(Kind):
    name = "latency"
    about = "pointer-chasing load latency over a buffer (L1 / L2 / L3 / DRAM)"
    params = LatencyParams
    defaults = {"hops": 1 << 23, "pages": "thp"}
    required = ("buffer_size",)
    metric = "ns_per_hop_min"
    metric_label = "ns/hop"
    higher_is_better = False
    table_cols = ("buffer_size", "pages", "hops", "ns_per_hop_min", "ns_per_hop_median", "core_cycles_per_hop",
                  "dtlb_miss_per_hop", "llc_miss_per_hop", "huge_bytes")

    def skip_reason(self, p, host, host_cfg):
        if p["pages"] not in ("4k", "thp", "2m"):
            return "latency supports pages 4k / thp / 2m"
        if p["buffer_size"] < 64 or p["buffer_size"] % 64:
            return "buffer_size must be a multiple of 64 and >= 64"
        if p["pages"] == "2m":
            need = -(-p["buffer_size"] // PAGE_BYTES["2m"])
            hp = host.get("memory", {}).get("hugepages", {}).get("2048kB", {})
            if hp.get("free", 0) < need:
                return f"needs {need} free 2m huge pages, host has {hp.get('free', 0)}"
        return None

    def estimate_s(self, p):
        ns_hop = 100.0 if p["buffer_size"] > (64 << 20) else 10.0 if p["buffer_size"] > (1 << 20) else 2.0
        lines = p["buffer_size"] // 64
        build = lines * (40e-9 if p["buffer_size"] > (64 << 20) else 10e-9)
        return 0.2 + build + lines * ns_hop * 1e-9 + p["repeats"] * p["hops"] * ns_hop * 1e-9

    def timeout_s(self, p):
        return 60 + 10 * self.estimate_s(p)

    def repeat_rows(self, core):
        rows = []
        hz = core.get("tsc_hz")
        for rep in core.get("repeats", []):
            ns_hop = rep["ns"] / rep["hops"]
            rows.append({
                "ns_per_hop_min": ns_hop,
                "ns_per_hop_median": ns_hop,
                "ns_per_hop_max": ns_hop,
                "cycles_per_hop": rep["tsc_cycles"] / rep["hops"] if hz else None,
                "core_cycles_per_hop": _per(rep, "cycles"),
                "freq_ghz": rep["cycles"] / rep["ns"] if rep.get("cycles") is not None and rep["ns"] else None,
                "dtlb_miss_per_hop": _per(rep, "dtlb_miss"),
                "llc_miss_per_hop": _per(rep, "llc_miss"),
                "instructions_per_hop": _per(rep, "instructions"),
                "minflt": rep.get("minflt"),
                "nivcsw": rep.get("nivcsw"),
                "huge_bytes": core.get("huge_bytes"),
            })
        return rows

    def run_cols(self, core):
        return {k: core.get(k) for k in ("lines", "mapped_bytes", "build_ns", "warmup_ns")}

    def describe(self, p):
        return {"what": "chase", "size": p.get("buffer_size"), "where": p.get("pages")}

    def live(self, agg):
        v, c = agg.get("ns_per_hop_min"), agg.get("core_cycles_per_hop")
        first = f"{v:.2f} ns/hop" if isinstance(v, (int, float)) else "-"
        return first, (f"{c:.1f} cycles/hop" if isinstance(c, (int, float)) else "")


KIND = Latency()
