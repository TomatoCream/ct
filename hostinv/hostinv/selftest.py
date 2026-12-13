"""Self-test: the native probe (probe/hostinv-probe.c) pinned to one CPU: TSC, read bandwidth, DRAM latency."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .sources import unavailable

PROJECT = Path(__file__).resolve().parents[1]


def probe_path() -> str | None:
    env = os.environ.get("HOSTINV_PROBE")
    if env:
        return env
    local = PROJECT / "build" / "hostinv-probe"
    if local.exists():
        return str(local)
    return shutil.which("hostinv-probe")


def default_cpu(topo: dict[str, Any]) -> int:
    """Second physical core of the first L3 group (CPU 0 is the busiest: IRQs, housekeeping)."""
    groups = topo.get("physical_cores_by_l3") if isinstance(topo, dict) else None
    if not groups:
        return 0
    g = groups[0]
    return g[1] if len(g) > 1 else g[0]


def run(cpu: int, timeout: float = 60) -> dict[str, Any]:
    exe = probe_path()
    if not exe:
        return unavailable("probe not built (just probe)")
    try:
        r = subprocess.run([exe, "--cpu", str(cpu)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return unavailable(f"probe timed out after {timeout:g} s")
    except OSError as e:
        return unavailable(f"probe: {e.strerror}")
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
    if r.returncode != 0 or not lines:
        return unavailable(f"probe exit {r.returncode}: {r.stderr.strip()[:200]}")
    out = json.loads(lines[-1])
    out.pop("sink", None)
    out["cpu"] = cpu
    return out
