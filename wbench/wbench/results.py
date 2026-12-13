"""Headline numbers from passes / blocks, and runs.csv / runs.parquet / repeats.csv."""

from __future__ import annotations

import gzip
import json
import statistics
from pathlib import Path
from typing import Any

import polars as pl

COUNTER_COLS = ["cycles", "instructions", "llc_miss", "dtlb_miss", "page_faults"]


def _med(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _sum(rows: list[dict], key: str) -> float | None:
    vals = [r.get(key) for r in rows]
    if not vals or any(v is None for v in vals):
        return None
    return float(sum(vals))


def headline(passes: list[dict[str, Any]], tsc_hz: float | None = None) -> dict[str, Any]:
    """Headline numbers for one repeat from its pass rows.

    steady passes -> gb_per_s min/median/max, msgs/s, ns/msg, cycles/byte;
    first_touch is kept apart (ft_*); warmup is ignored.
    """
    steady = [p for p in passes if p["phase"] == "steady" and p["ns"] > 0]
    ft = [p for p in passes if p["phase"] == "first_touch" and p["ns"] > 0]
    out: dict[str, Any] = {}
    gbps = [p["bytes"] / p["ns"] for p in steady]
    out["gb_per_s_min"] = min(gbps) if gbps else None
    out["gb_per_s_median"] = _med(gbps)
    out["gb_per_s_max"] = max(gbps) if gbps else None
    out["msgs_per_s_median"] = _med([p["msgs"] / p["ns"] * 1e9 for p in steady])
    out["ns_per_msg_median"] = _med([p["ns"] / p["msgs"] for p in steady if p["msgs"]])
    if tsc_hz:
        out["cycles_per_byte"] = _med([p["ns"] * tsc_hz / 1e9 / p["bytes"] for p in steady])
    else:
        out["cycles_per_byte"] = _med([p["tsc_cycles"] / p["bytes"] for p in steady if p.get("tsc_cycles")])
    out["core_cycles_per_byte"] = _med([p["cycles"] / p["bytes"] for p in steady if p.get("cycles") is not None])
    out["freq_ghz"] = _med([p["cycles"] / p["ns"] for p in steady if p.get("cycles") is not None])

    kib = _sum(steady, "bytes")
    for key in ("llc_miss", "dtlb_miss", "instructions"):
        tot = _sum(steady, key)
        out[f"{key}_per_kib"] = tot / (kib / 1024) if (tot is not None and kib) else None

    ftg = [p["bytes"] / p["ns"] for p in ft]
    out["ft_gb_per_s_min"] = min(ftg) if ftg else None
    out["ft_gb_per_s_median"] = _med(ftg)
    out["ft_gb_per_s_max"] = max(ftg) if ftg else None
    faults = None
    if ft:
        f = ft[0].get("page_faults")
        faults = f if f is not None else ft[0].get("minflt")
    out["ft_page_faults"] = faults
    # extra time of the first pass over a steady pass of the same bytes, per fault
    if ft and faults and out["gb_per_s_median"]:
        extra = ft[0]["ns"] - ft[0]["bytes"] / out["gb_per_s_median"]
        out["ft_ns_per_fault"] = extra / faults
    else:
        out["ft_ns_per_fault"] = None

    all_p = [p for p in passes if p["phase"] != "first_touch"]
    msgs = _sum(steady, "msgs")
    sc = _sum(steady, "syscalls")
    out["syscalls_per_msg"] = sc / msgs if (sc is not None and msgs) else None
    out["minflt"] = _sum(all_p, "minflt")
    out["nivcsw"] = _sum(all_p, "nivcsw")
    out["truncated"] = any(p.get("truncated") for p in passes)
    return out


def passes_from_blocks(blocks: pl.DataFrame) -> list[dict[str, Any]]:
    """Aggregates blocks.csv rows into pass rows (ns = sum of block times)."""
    aggs = [pl.col("ns").sum(), pl.col("bytes").sum(), pl.col("msgs").sum(), pl.col("block").count().alias("blocks")]
    for c in COUNTER_COLS:
        if c in blocks.columns:
            aggs.append(pl.when(pl.col(c).null_count() == 0).then(pl.col(c).sum()).otherwise(None).alias(c))
    df = blocks.group_by(["repeat", "pass", "phase"], maintain_order=True).agg(aggs).sort(["repeat", "pass"])
    rows = df.to_dicts()
    for r in rows:
        r.setdefault("syscalls", None)
        r.setdefault("minflt", None)
        r.setdefault("nivcsw", None)
        r["truncated"] = False
    return rows


def read_blocks(run_dir: Path) -> pl.DataFrame | None:
    for name in ("blocks.csv.gz", "blocks.csv"):
        p = run_dir / name
        if p.exists():
            data = gzip.decompress(p.read_bytes()) if name.endswith(".gz") else p.read_bytes()
            return pl.read_csv(data, infer_schema_length=10000)
    return None


def aggregate_repeats(per_repeat: list[dict[str, Any]]) -> dict[str, Any]:
    """Run row = median across repeats; min of mins, max of maxes."""
    if not per_repeat:
        return {}
    out: dict[str, Any] = {}
    for k in per_repeat[0]:
        vals = [r[k] for r in per_repeat if r.get(k) is not None]
        if k == "truncated":
            out[k] = any(vals)
        elif k.endswith("_min"):
            out[k] = min(vals) if vals else None
        elif k.endswith("_max"):
            out[k] = max(vals) if vals else None
        else:
            out[k] = _med(vals) if vals and all(isinstance(v, (int, float)) for v in vals) else (vals[0] if vals else None)
    out["repeats_ok"] = len(per_repeat)
    return out


PARAM_COLS = [
    "method", "msg_size", "region_size", "align", "create", "pages", "prefault", "pattern", "fence",
    "warmup_passes", "passes", "repeats", "max_pass_s", "perf", "threads", "reader",
]


def run_rows(run_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(runs.csv row, repeats.csv rows) for one run folder."""
    rj = json.loads((run_dir / "run.json").read_text())
    params = rj.get("params", {})
    base: dict[str, Any] = {"run_id": rj["run_id"], "group": ",".join(rj.get("groups", []))}
    base.update({k: params.get(k) for k in PARAM_COLS})
    base["status"] = rj.get("status")
    base["reason"] = rj.get("reason")
    base["headline_valid"] = rj.get("headline_valid")
    base["cpu"] = rj.get("cpu")
    base["host_hash"] = rj.get("host_hash")
    core = rj.get("core") or {}
    for k in ("header_bytes", "payload_bytes", "stride", "msgs_per_pass", "stage_fill_ns", "tsc_hz"):
        base[k] = core.get(k)
    base["syscalls_per_msg_trace"] = rj.get("syscalls_per_msg_trace")
    reps = []
    for rep in core.get("repeats", []):
        h = headline(rep["passes"], core.get("tsc_hz"))
        row = {
            "create_ns": rep.get("create_ns"),
            "prefault_ns": rep.get("prefault_ns"),
            "huge_bytes": rep.get("huge_bytes"),
            "populate_via": rep.get("populate_via"),
        }
        row.update(h)
        reps.append(row)
    run_row = dict(base)
    run_row.update(aggregate_repeats(reps))
    rep_rows = [dict(base, repeat=i, **r) for i, r in enumerate(reps)]
    return run_row, rep_rows


def write_tables(suite_dir: Path) -> pl.DataFrame:
    runs, reps = [], []
    for d in sorted(suite_dir.glob("r[0-9]*-*")):
        if (d / "run.json").exists():
            r, rr = run_rows(d)
            runs.append(r)
            reps.extend(rr)
    df = pl.DataFrame(runs, infer_schema_length=None) if runs else pl.DataFrame()
    if runs:
        df.write_csv(suite_dir / "runs.csv")
        df.write_parquet(suite_dir / "runs.parquet")
    if reps:
        pl.DataFrame(reps, infer_schema_length=None).write_csv(suite_dir / "repeats.csv")
    return df
