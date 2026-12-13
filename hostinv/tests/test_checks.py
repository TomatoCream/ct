"""Each built-in check fires on an inventory made to trigger it, and not on a clean one."""

import copy

import pytest

from hostinv import check, register_check
from hostinv.model import Check

NEEDS = {"hugepages_2m": 512, "hugepages_1g": 1, "thp": True, "thp_shmem": "advise", "memlock_bytes": 1 << 30}


@pytest.fixture
def clean(inv):
    d = inv("amd-laptop").to_json()
    s = d["sections"]
    s["frequency"]["boost"] = False
    s["power"]["on_ac"] = True
    s["memory"]["hugepages"]["2048kB"]["nr"] = 520
    s["memory"]["hugepages"]["1048576kB"] = {"nr": 1, "free": 1}
    s["memory"]["thp"] = {"enabled": "madvise", "shmem_enabled": "advise"}
    s["memory"]["mounts"] = [{"mount": "/mnt/h", "type": "hugetlbfs", "pagesize": "2M", "writable": True}]
    s["memory"]["rlimits"]["memlock_bytes"] = "unlimited"
    s["kernel"]["sysctls"]["kernel.perf_event_paranoid"] = -1
    s["kernel"]["cgroup"] = {"path": "/", "cpu.max": "max 100000"}
    s["dimms"] = {"source": "sudo", "dimms": []}
    d["state"]["loadavg"] = [0.1, 0.1, 0.1]
    return d


def ids(d, needs=NEEDS):
    return [c.id for c in check(d, needs)]


def test_clean_has_none(clean):
    assert ids(clean) == []


def _set(d, path, v):
    *head, last = path.split("/")
    for k in head:
        d = d.setdefault(k, {})
    d[last] = v


TRIGGERS = {
    "governor-not-performance": [("sections/frequency/governor", "powersave"), ("sections/frequency/epp", "power")],
    "mixed-governors": [("sections/frequency/governor", {"policy0": "performance", "policy1": "powersave"})],
    "on-battery": [("sections/power/on_ac", False)],
    "boost-on": [("sections/frequency/boost", True)],
    "thp-never": [("sections/memory/thp/enabled", "never")],
    "thp-shmem-never": [("sections/memory/thp/shmem_enabled", "never")],
    "no-hugepages": [("sections/memory/hugepages/2048kB/nr", 0)],
    "hugetlbfs-not-writable": [("sections/memory/mounts", [{"mount": "/mnt/h1", "type": "hugetlbfs",
                                                             "pagesize": "1G", "writable": False}])],
    "perf-paranoid": [("sections/kernel/sysctls/kernel.perf_event_paranoid", 2)],
    "memlock-low": [("sections/memory/rlimits/memlock_bytes", 65536)],
    "irqbalance-with-isolcpus": [("sections/kernel/irqbalance_running", True),
                                 ("sections/kernel/boot_params", {"isolcpus": "2-3"})],
    "non-tsc-clocksource": [("sections/kernel/clocksource/current", "hpet")],
    "no-invariant-tsc": [("sections/cpu/invariant_tsc", False)],
    "smt-off": [("sections/topology/smt_control", "off")],
    "cgroup-capped": [("sections/kernel/cgroup/cpu.max", "200000 100000")],
    "virtualised": [("sections/identity/virtualization", "kvm")],
    "dimms-unknown": [("sections/dimms", {"unavailable": "dmidecode needs root"})],
    "busy-host": [("state/loadavg", [3.0, 1.0, 1.0])],
}


@pytest.mark.parametrize("cid", sorted(TRIGGERS))
def test_fires(clean, cid):
    d = copy.deepcopy(clean)
    for path, v in TRIGGERS[cid]:
        _set(d, path, v)
    assert cid in ids(d)


def test_every_builtin_has_a_trigger():
    import inspect

    from hostinv import checks

    src = inspect.getsource(checks.builtin)
    import re

    assert set(re.findall(r'id="([a-z0-9-]+)"', src)) == set(TRIGGERS)


def test_epp_performance_counts_as_performance(clean):
    d = copy.deepcopy(clean)
    d["sections"]["frequency"].update(governor="powersave", driver="amd-pstate-epp", epp="performance")
    assert "governor-not-performance" not in ids(d)


def test_needs_gate(clean):
    d = copy.deepcopy(clean)
    d["sections"]["memory"]["hugepages"]["2048kB"]["nr"] = 0
    assert "no-hugepages" not in ids(d, needs={})


def test_register_check(clean):
    register_check(lambda inv, needs: Check(id="custom", level="info", message="m") if needs.get("x") else None)
    try:
        assert "custom" in ids(clean, {**NEEDS, "x": 1})
    finally:
        from hostinv import checks

        checks._extra.clear()


def test_fixture_machines(inv):
    assert {"governor-not-performance", "irqbalance-with-isolcpus"} <= set(ids(inv("intel-desktop").to_json(), {}))
    assert {"virtualised", "non-tsc-clocksource", "cgroup-capped", "no-invariant-tsc"} <= set(
        ids(inv("vm").to_json(), {}))
