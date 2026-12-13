"""Test kind "c2c": the core-to-core hand-off floor (plan 004 §10.3).

Two threads ping-pong `lines` cache lines between two CPUs chosen by `placement`
(same_l3, cross_l3, smt_sibling) or every pair of physical cores (matrix).
one-way = round trip / 2. C++: src/c2c/.
"""

from __future__ import annotations

from typing import Any, Literal

from .. import placement as plc
from .base import Kind, Strict, size_validator

PLACEMENTS = ("same_l3", "cross_l3", "spread", "smt_sibling", "explicit", "matrix")


class C2cParams(Strict):
    placement: Literal[PLACEMENTS] | None = None  # type: ignore[valid-type]  (shared with ring)
    lines: int | None = None
    round_trips: int | None = None
    matrix_round_trips: int | None = None

    v_sizes = size_validator("lines", "round_trips", "matrix_round_trips")


def _topo(host: dict[str, Any]) -> dict[str, Any]:
    return host.get("topology") or {}


class C2c(Kind):
    name = "c2c"
    about = "core-to-core hand-off floor: ping-pong of 1..N cache lines between two CPUs"
    params = C2cParams
    defaults = {"placement": "same_l3", "lines": 1, "round_trips": 0, "matrix_round_trips": 20000,
                "repeats": 1, "perf": "off"}
    metric = "one_way_p50_ns"
    metric_label = "ns one-way"
    higher_is_better = False
    table_cols = ("placement", "lines", "cpu_a", "cpu_b", "one_way_min_ns", "one_way_p50_ns", "one_way_p99_ns",
                  "one_way_p999_ns")

    def normalize(self, p):
        p.pop("pages", None)
        if p.get("placement") != "matrix":
            p.pop("matrix_round_trips", None)
        else:
            p.pop("round_trips", None)
        return p

    def skip_reason(self, p, host, host_cfg):
        if p["placement"] in ("spread", "explicit"):
            return f"c2c placement is same_l3, cross_l3, smt_sibling or matrix, not {p['placement']}"
        if not 1 <= p["lines"] <= 65536:
            return "lines must be 1..65536"
        if p["perf"] not in ("off", "counters"):
            return "c2c supports perf off only"
        try:
            plc.place_c2c(p, _topo(host), host_cfg)
        except plc.NoFit as e:
            return str(e)
        return None

    def _place(self, p, host, host_cfg):
        return plc.place_c2c(p, _topo(host), host_cfg)

    def cpus(self, p, host, host_cfg):
        pl = self._place(p, host, host_cfg)
        return pl["cpus"] if "cpus" in pl else [pl["cpu_a"], pl["cpu_b"]]

    def core_extra_args(self, p, host, host_cfg):
        pl = self._place(p, host, host_cfg)
        if "cpus" in pl:
            return ["--cpus", ",".join(map(str, pl["cpus"]))]
        return ["--cpu_a", str(pl["cpu_a"]), "--cpu_b", str(pl["cpu_b"])]

    def estimate_s(self, p):
        if p["placement"] == "matrix":
            return 2 + 240 * p["matrix_round_trips"] * 300e-9
        n = p["round_trips"] or max(20000, 1000000 // p["lines"])
        return 1.5 + n * (100e-9 + p["lines"] * 12e-9)

    def timeout_s(self, p):
        return 120 + 10 * self.estimate_s(p)

    def repeat_rows(self, core):
        rows = []
        for rep in core.get("repeats", []):
            ow = rep.get("one_way") or {}
            row = {f"one_way_{k}_ns": ow.get(k) for k in ("min", "p50", "p90", "p99", "p999", "max", "mean")}
            row["pairs"] = rep.get("pairs")
            rows.append(row)
        return rows

    def run_cols(self, core):
        return {k: core.get(k) for k in ("cpu_a", "cpu_b", "round_trips", "matrix_file")}

    def describe(self, p):
        return {"what": f"c2c {p.get('lines')} line(s)", "size": (p.get("lines") or 1) * 64, "where": p.get("placement")}

    def live(self, agg):
        v, p99 = agg.get("one_way_p50_ns"), agg.get("one_way_p99_ns")
        if v is None and agg.get("pairs"):
            return f"{int(agg['pairs'])} pairs", "matrix.csv"
        first = f"{v:.1f} ns one-way p50" if isinstance(v, (int, float)) else "-"
        return first, (f"p99 {p99:.1f} ns" if isinstance(p99, (int, float)) else "")


KIND = C2c()
