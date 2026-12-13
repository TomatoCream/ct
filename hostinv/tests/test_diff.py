import copy

import pytest

import hostinv
from hostinv.diff import compatible, diff, exit_code


def test_same_is_zero(inv):
    a = inv("amd-laptop")
    assert exit_code(diff(a, copy.deepcopy(a))) == 0


def test_other_machine_breaking(inv):
    e = diff(inv("amd-laptop"), inv("intel-desktop"))
    assert exit_code(e) == 3
    assert any(x.path.startswith("cpu.") and x.severity == "breaking" for x in e)


def test_settings_major(inv):
    a = inv("intel-desktop")
    b = copy.deepcopy(a)
    b.sections["frequency"]["governor"] = "performance"
    e = diff(a, b)
    assert [(x.path, x.severity) for x in e] == [("frequency.governor", "major")]
    assert exit_code(e) == 2


def test_platform_minor_and_microcode_major(inv):
    a = inv("intel-desktop")
    b = copy.deepcopy(a)
    b.sections["os"]["release"]["VERSION_ID"] = "14"
    assert exit_code(diff(a, b)) == 1
    b.sections["cpu"]["microcode"] = "0x2d"
    assert exit_code(diff(a, b)) == 2


def test_software_minor(inv):
    a = inv("vm")
    b = copy.deepcopy(a)
    b.sections["software"]["tools"]["python"] = "3.99"
    e = diff(a, b)
    assert exit_code(e) == 1 and e[0].severity == "minor"


def test_volatile_only_with_all(inv):
    a = inv("intel-desktop")
    b = copy.deepcopy(a)
    b.sections["os"]["uptime_s"] = 1.0
    assert diff(a, b) == []
    e = diff(a, b, all=True)
    assert [(x.path, x.severity) for x in e] == [("os.uptime_s", "info")]


def test_flags_order_ignored(inv):
    a = inv("amd-laptop")
    b = copy.deepcopy(a)
    b.sections["cpu"]["flags"] = list(reversed(b.sections["cpu"]["flags"]))
    assert diff(a, b) == []


def test_topology_order_matters(inv):
    a = inv("amd-laptop")
    b = copy.deepcopy(a)
    b.sections["topology"]["l3_groups"] = list(reversed(b.sections["topology"]["l3_groups"]))
    assert diff(a, b)[0].severity == "breaking"


@pytest.mark.parametrize("bw,sev", [(40.0, "major"), (35.0, "info")])
def test_self_test_drift(inv, bw, sev):
    a = inv("vm")
    b = copy.deepcopy(a)
    a.self_test = {"read_bw_gbps": 34.0}
    b.self_test = {"read_bw_gbps": bw}
    e = diff(a, b, all=True)
    assert e[0].path == "self_test.read_bw_gbps" and e[0].severity == sev


def test_compatible(inv):
    a = inv("vm")
    b = copy.deepcopy(a)
    b.hashes = {**a.hashes, "software": "x", "all": "y"}
    assert compatible(a, b)
    assert not compatible(a, b, allow=set())
    assert not compatible(inv("vm"), inv("arm-min"))


def test_load_roundtrip_and_schema(inv, tmp_path):
    i = inv("arm-min")
    p = hostinv.save(i, tmp_path)
    j = hostinv.load(p)
    assert j.hashes == i.hashes and diff(i, j) == []
    p.write_text(p.read_text().replace('"schema": 1', '"schema": 99'))
    with pytest.raises(ValueError, match="schema 99"):
        hostinv.load(p)
