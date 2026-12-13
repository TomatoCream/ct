from types import SimpleNamespace

from ct.inventory import needs_for, run_record


def run(**p):
    return SimpleNamespace(params=p)


def test_needs_follow_runs():
    n = needs_for([run(test="write", pages="2m", prefault="mlock", region_size=1 << 30, create="hugetlbfs"),
                   run(test="write", pages="thp", create="shm_open", prefault="madvise", region_size=1 << 20)])
    assert n == {"governor": "performance", "hugepages_2m": 512, "thp": True, "thp_shmem": "advise",
                 "memlock_bytes": 1 << 30}
    assert needs_for([run(test="latency", pages="4k")]) == {"governor": "performance"}


def test_run_record_flags():
    inv = SimpleNamespace(host="h", hashes={"all": "x"}, state={"governor": "performance", "boost": True})
    before = {"governor": "performance", "boost": True}
    after = {"governor": "powersave", "boost": True}
    r = run_record(inv, before, after)
    assert r["drift"] == ["governor-changed@end"] and r["hashes"] == {"all": "x"}
    r = run_record(inv, after, after)
    assert r["drift"] == ["governor-changed@prepare"]
