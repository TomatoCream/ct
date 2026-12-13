def test_amd_two_l3_groups(inv):
    t = inv("amd-laptop").sections["topology"]
    assert len(t["l3_groups"]) == 2
    assert t["l3_groups"][0][:8] == list(range(8))
    assert t["smt_siblings"]["0"] == [0, 16]
    assert t["physical_cores_by_l3"] == [list(range(8)), list(range(8, 16))]
    assert t["smt_control"] == "on"


def test_intel_one_group(inv):
    t = inv("intel-desktop").sections["topology"]
    assert t["l3_groups"] == [list(range(16))]
    assert t["physical_cores_by_l3"] == [list(range(8))]
    assert t["smt_siblings"]["9"] == [1, 9]


def test_vm_no_smt(inv):
    t = inv("vm").sections["topology"]
    assert t["physical_cores_by_l3"] == [[0, 1, 2, 3]]
    assert all(len(v) == 1 for v in t["smt_siblings"].values())


def test_arm_without_caches(inv):
    t = inv("arm-min").sections["topology"]
    assert t["cpus"] == [0, 1, 2, 3] and t["physical_cores_by_l3"] == [[0, 1, 2, 3]]


def test_selftest_default_cpu():
    from hostinv.selftest import default_cpu

    assert default_cpu({"physical_cores_by_l3": [[0, 1, 2], [8, 9]]}) == 1
    assert default_cpu({"physical_cores_by_l3": [[0]]}) == 0
