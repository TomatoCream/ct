"""Feasibility: which runs can't be made on this host, and why. Estimated time.

Common checks live here; each test kind adds its own (ct/kinds/<kind>.py)."""

from __future__ import annotations

from typing import Any

from .kinds import KINDS
from .suite import Run


def skip_reason(run: Run, host: dict[str, Any], host_cfg: dict[str, Any] | None = None) -> str | None:
    """None if the run can be made, else the reason it is skipped."""
    p = run.params
    tools = host.get("tools", {})
    if p["perf"] in ("stat", "record") and not isinstance(tools.get("perf"), str):
        return "perf not available"
    if p["perf"] == "strace" and not isinstance(tools.get("strace"), str):
        return "strace not available"
    return KINDS[p["test"]].skip_reason(p, host, host_cfg or {})


def estimate_s(run: Run) -> float:
    """Rough wall time of one run, all repeats."""
    return KINDS[run.test].estimate_s(run.params)


def timeout_s(run: Run) -> float:
    return KINDS[run.test].timeout_s(run.params)
