from wbench.host import parse_cpulist, pick_cpu


def topo():
    # 2 L3 groups of 4 cores, SMT siblings c and c+8
    sib = {c: [c % 8, c % 8 + 8] for c in range(16)}
    return {"cpus": list(range(16)), "l3_groups": [[0, 1, 2, 3, 8, 9, 10, 11], [4, 5, 6, 7, 12, 13, 14, 15]],
            "smt_siblings": {str(k): v for k, v in sib.items()}}


def test_cpulist():
    assert parse_cpulist("0-3,8,10-11") == [0, 1, 2, 3, 8, 10, 11]


def test_auto_second_core():
    assert pick_cpu(topo())["cpu"] == 1


def test_reserve_excludes_sibling():
    # reserving 9 (sibling of 1) bans core 1 too
    assert pick_cpu(topo(), "auto", [9])["cpu"] == 2


def test_explicit():
    assert pick_cpu(topo(), 5)["cpu"] == 5
