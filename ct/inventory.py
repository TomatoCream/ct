"""ct <-> hostinv: the machine inventory per suite, a state snapshot around every run, drift flags.

results/<suite>/hosts/<host>.json   full inventory (hostinv schema 1), collected at the start of `ct run`
results/<suite>/hosts/<host>.raw/   raw command output behind it (redacted)
results/<suite>/hosts/history/      earlier inventories (<host>-<hash>.json) when the machine changed
run.json "hostinv"                  inventory hashes + snapshot before / after the run + drift flags
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import hostinv

from . import host as hostmod
from .suite import Run


def needs_for(runs: list[Run]) -> dict[str, Any]:
    """What the suite's runs ask of the host (for hostinv checks)."""
    pages = {r.params.get("pages") for r in runs if r.params.get("test") != "ring" or r.params.get("medium") == "shm"}
    prefault = {r.params.get("prefault") for r in runs}
    needs: dict[str, Any] = {"governor": "performance"}
    if "2m" in pages:
        needs["hugepages_2m"] = 512
    if "1g" in pages:
        needs["hugepages_1g"] = 1
    if "thp" in pages:
        needs["thp"] = True
        if any(r.params.get("create") in ("shm_open", "memfd", "sysv", "anon_shared") for r in runs):
            needs["thp_shmem"] = "advise"
    if "mlock" in prefault:
        needs["memlock_bytes"] = max((r.params.get("region_size") or 0) for r in runs)
    return needs


def suite_inventory(suite_dir: Path, binary: str, runs: list[Run], self_test: bool, cpu: int
                    ) -> tuple[hostinv.Inventory, list[hostinv.DiffEntry]]:
    """Collect, compare with the inventory already in the folder (major and above), save."""
    hostinv.register("ct-core", lambda: hostmod.core_version(binary), category="software")
    try:
        inv = hostinv.collect(self_test=self_test, self_test_cpu=cpu, needs=needs_for(runs))
    finally:
        hostinv.unregister("ct-core")
    hosts = suite_dir / "hosts"
    prev_file = hosts / f"{inv.host}.json"
    changes: list[hostinv.DiffEntry] = []
    if prev_file.exists():
        try:
            prev = hostinv.load(prev_file)
        except ValueError:
            prev = None
        if prev is not None:
            changes = hostinv.diff(prev, inv)
            if prev.hashes.get("all") != inv.hashes.get("all"):
                # kept runs may point at the old inventory: keep it, by hash
                hist = hosts / "history"
                hist.mkdir(parents=True, exist_ok=True)
                (hist / f"{prev.host}-{prev.hashes['all']}.json").write_text(prev_file.read_text())
    hostinv.save(inv, hosts)
    return inv, changes


def snapshot(cpus: int | list[int]) -> dict[str, Any]:
    return hostinv.snapshot(cpus=[cpus] if isinstance(cpus, int) else list(cpus))


def run_record(inv: hostinv.Inventory, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """For run.json: since the suite started (@prepare) and during the run (@end)."""
    flags = [f"{f}@prepare" for f in hostinv.drift(inv.state, before)]
    flags += [f"{f}@end" for f in hostinv.drift(before, after)]
    return {"host": inv.host, "hashes": inv.hashes, "snapshots": {"prepare": before, "end": after}, "drift": flags}
