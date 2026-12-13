"""runs.csv / runs.parquet / repeats.csv from run folders. Headline numbers come
from each test kind (ct/kinds/<kind>.py: repeat_rows + aggregate)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import polars as pl

from .kinds import KINDS
from .kinds.base import aggregate_repeats  # noqa: F401  (re-export)
from .kinds.write import headline, passes_from_blocks  # noqa: F401  (re-export)


def read_blocks(run_dir: Path) -> pl.DataFrame | None:
    for name in ("blocks.csv.gz", "blocks.csv"):
        p = run_dir / name
        if p.exists():
            data = gzip.decompress(p.read_bytes()) if name.endswith(".gz") else p.read_bytes()
            return pl.read_csv(data, infer_schema_length=10000)
    return None


def run_rows(run_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(runs.csv row, repeats.csv rows) for one run folder."""
    rj = json.loads((run_dir / "run.json").read_text())
    params = dict(rj.get("params", {}))
    params.setdefault("test", "write")  # results from before test kinds existed
    kind = KINDS[params["test"]]
    base: dict[str, Any] = {"run_id": rj["run_id"], "group": ",".join(rj.get("groups", [])), "test": params["test"]}
    base.update({k: v for k, v in params.items() if k != "test"})
    for k in ("status", "reason", "headline_valid", "cpu", "host_hash", "syscalls_per_msg_trace"):
        base[k] = rj.get(k)
    hi = rj.get("hostinv") or {}
    base["drift"] = " ".join(hi.get("drift", [])) if hi else None
    base["hw_hash"] = (hi.get("hashes") or {}).get("hardware")
    base["settings_hash"] = (hi.get("hashes") or {}).get("settings")
    core = rj.get("core") or {}
    base["tsc_hz"] = core.get("tsc_hz")
    base.update(kind.run_cols(core))
    reps = kind.repeat_rows(core) if core else []
    run_row = dict(base)
    run_row.update(kind.aggregate(reps))
    rep_rows = [dict(base, repeat=i, **r) for i, r in enumerate(reps)]
    return run_row, rep_rows


def _frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    """Rows of different kinds have different columns: union, missing = null."""
    cols: dict[str, None] = {}
    for r in rows:
        cols.update(dict.fromkeys(r))
    return pl.DataFrame([{c: r.get(c) for c in cols} for r in rows], infer_schema_length=None)


def write_tables(suite_dir: Path) -> pl.DataFrame:
    runs, reps = [], []
    for d in sorted(suite_dir.glob("r[0-9]*-*")):
        if (d / "run.json").exists():
            r, rr = run_rows(d)
            runs.append(r)
            reps.extend(rr)
    df = _frame(runs) if runs else pl.DataFrame()
    if runs:
        df.write_csv(suite_dir / "runs.csv")
        df.write_parquet(suite_dir / "runs.parquet")
    if reps:
        _frame(reps).write_csv(suite_dir / "repeats.csv")
    return df
