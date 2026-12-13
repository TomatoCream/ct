"""What every test kind provides. See ct/kinds/__init__.py for the registry."""

from __future__ import annotations

import statistics
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..sizes import parse_size


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommonParams(Strict):
    """Keys every test kind takes."""

    test: str | None = None
    repeats: int | None = None
    perf: Literal["off", "counters", "stat", "record", "strace"] | None = None
    pages: Literal["4k", "thp", "2m", "1g"] | None = None


COMMON_DEFAULTS: dict[str, Any] = {"repeats": 3, "perf": "counters", "pages": "4k"}


def size_validator(*fields: str):
    """pydantic validator accepting 64 / '4k' / '1g' for the given fields."""

    @field_validator(*fields, mode="before")
    @classmethod
    def _v(cls, v: Any) -> Any:
        return None if v is None else parse_size(v)

    return _v


def med(xs: list[Any]) -> float | None:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def aggregate_repeats(per_repeat: list[dict[str, Any]]) -> dict[str, Any]:
    """Run row from repeat rows: *_min = min, *_max = max, bools = any, numbers = median."""
    if not per_repeat:
        return {}
    out: dict[str, Any] = {}
    for k in per_repeat[0]:
        vals = [r[k] for r in per_repeat if r.get(k) is not None]
        if vals and all(isinstance(v, bool) for v in vals):
            out[k] = any(vals)
        elif k.endswith("_min"):
            out[k] = min(vals) if vals else None
        elif k.endswith("_max"):
            out[k] = max(vals) if vals else None
        elif vals and all(isinstance(v, (int, float)) for v in vals):
            out[k] = med(vals)
        else:
            out[k] = vals[0] if vals else None
    out["repeats_ok"] = len(per_repeat)
    return out


class Kind:
    """One test kind. Subclass, set the class attributes, register in kinds/__init__.py.

    The C++ side is `int run_<name>(const ArgMap&)` in src/<name>/, listed in src/main.cpp.
    """

    name: str = ""
    about: str = ""
    params: type[Strict] = Strict  # kind-specific keys, every field Optional
    defaults: dict[str, Any] = {}  # built-in defaults for this kind (over COMMON_DEFAULTS)
    required: tuple[str, ...] = ()
    metric: str = ""  # headline column for --best-by / the live table
    metric_label: str = ""
    higher_is_better: bool = True
    table_cols: tuple[str, ...] = ()  # extra runs.csv columns shown by `ct show`
    execution: str = "single"  # "single": one pinned ct-core per run; "agent": workers via the node agent
    repeat_as_runs: bool = False  # True: `repeats: K` expands into K runs (repeat = 0..K-1)

    @property
    def keys(self) -> set[str]:
        return set(CommonParams.model_fields) | set(self.params.model_fields)

    def hash_params(self, p: dict[str, Any]) -> dict[str, Any]:
        """What the run id hashes (default: every resolved parameter)."""
        return p

    def cpus(self, p: dict[str, Any], host: dict[str, Any], host_cfg: dict[str, Any]) -> list[int]:
        """CPUs the run uses (process affinity, state snapshots)."""
        return [host["writer"]["cpu"]]

    def core_extra_args(self, p: dict[str, Any], host: dict[str, Any], host_cfg: dict[str, Any]) -> list[str]:
        """Extra ct-core arguments decided on this host (e.g. CPUs from the topology)."""
        return []

    def normalize(self, p: dict[str, Any]) -> dict[str, Any]:
        """Drop keys that don't apply, fill implied ones (so equal runs hash equal)."""
        return p

    def skip_reason(self, p: dict[str, Any], host: dict[str, Any], host_cfg: dict[str, Any]) -> str | None:
        return None

    def estimate_s(self, p: dict[str, Any]) -> float:
        return 1.0

    def timeout_s(self, p: dict[str, Any]) -> float:
        return 600.0

    def repeat_rows(self, core: dict[str, Any]) -> list[dict[str, Any]]:
        """Headline numbers, one dict per repeat, from ct-core's summary."""
        return []

    def aggregate(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        return aggregate_repeats(rows)

    def run_cols(self, core: dict[str, Any]) -> dict[str, Any]:
        """Run-level columns from the summary (not per repeat)."""
        return {}

    def describe(self, p: dict[str, Any]) -> dict[str, Any]:
        """Short labels for tables: what, size, where."""
        return {"what": self.name, "size": None, "where": p.get("pages")}

    def live(self, agg: dict[str, Any]) -> tuple[str, str]:
        """(headline, secondary) strings for the live table."""
        v = agg.get(self.metric)
        return (f"{v:.3g} {self.metric_label}" if isinstance(v, (int, float)) else "-", "")
