"""Per collector: parsed output (minus volatile leaves) equals the checked-in expected JSON.

Regenerate after an intended change: UPDATE_EXPECTED=1 pytest tests/test_collectors.py
"""

import json
import os
from pathlib import Path

import pytest
from conftest import MACHINES

from hostinv.hashing import split

EXPECTED = Path(__file__).resolve().parent / "expected"


def stable(inv) -> dict:
    parts = split(inv.sections, inv.rules)
    out: dict = {}
    for cat in ("hardware", "platform", "software", "settings"):
        for sec, body in parts[cat].items():
            out.setdefault(sec, {})[cat] = body
    return out


@pytest.mark.parametrize("machine", MACHINES)
def test_expected(machine, inv):
    got = json.loads(json.dumps(stable(inv(machine)), sort_keys=True, default=str))
    f = EXPECTED / f"{machine}.json"
    if os.environ.get("UPDATE_EXPECTED") or not f.exists():
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n")
    assert got == json.loads(f.read_text())


def test_every_section_present(inv):
    names = {"identity", "os", "cpu", "topology", "caches", "frequency", "power", "memory", "dimms", "kernel",
             "security", "network", "time", "software"}
    for m in MACHINES:
        assert names <= set(inv(m).sections)


def test_cpu_derived(inv):
    c = inv("amd-laptop").sections["cpu"]
    assert c["avx512f"] and c["invariant_tsc"] and c["vendor"] == "AuthenticAMD"
    assert "CPU MHz" not in c["lscpu"] and "CPU(s) scaling MHz" not in c["lscpu"]
    arm = inv("arm-min").sections["cpu"]
    assert arm["vendor"] == "0x41" and not arm["avx2"] and "asimd" in arm["flags"]


def test_dimms_from_saved_file(inv):
    d = inv("intel-desktop").sections["dimms"]
    assert d["channels_populated"] == 2 and d["total_bytes"] == 32 << 30
    assert d["speed_mt_s"] == 4400  # min of configured speeds
    assert d["mixed"] is False
    assert d["source"].startswith("saved file")


def test_memory(inv):
    m = inv("amd-laptop").sections["memory"]
    assert m["hugepages"]["2048kB"]["nr"] >= 0
    assert m["thp"]["shmem_enabled"] in ("advise", "always", "never", "within_size", "deny", "force")
    assert all("mount" in x for x in m["mounts"])


def test_network_virtual_skipped_and_failures_recorded(inv):
    n = inv("vm").sections["network"]["interfaces"]
    assert "docker0" not in n and set(n) == {"lo", "ens5"}
    e = n["ens5"]
    assert e["speed_mbps"] == {"unavailable": "link down"}
    assert e["coalesce"]["unavailable"].startswith("ethtool exit 1")
    assert e["rings"]["max_rx"] == 16384 and e["rings"]["rx"] == 1024
    assert e["irqs"] == {"24 ens5-Tx-Rx-0": "0-3"}
    assert e["pci"]["address"] == "0000:00:05.0"


def test_time_chrony(inv):
    t = inv("intel-desktop").sections["time"]
    assert t["sync"] == "chrony" and t["chrony"]["stratum"] == 3
    assert t["chrony"]["offset_s"] == pytest.approx(-1.234e-6)
