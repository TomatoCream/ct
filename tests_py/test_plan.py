from ct.plan import skip_reason
from ct.suite import Run, resolve


def host(**mem):
    m = {
        "hugepages": {"2048kB": {"nr": 520, "free": 520}, "1048576kB": {"nr": 0, "free": 0}},
        "thp_shmem_enabled": "always within_size [advise] never deny force",
        "hugetlb_shm_group": "0",
        "user_gids": [1000],
        "memlock_bytes": 8 << 20,
    }
    m.update(mem)
    return {
        "cpu": {"flags": {"avx2": True, "avx512f": True}},
        "build": {"avx2": True, "avx512": True},
        "memory": m,
        "tools": {"perf": "perf 7", "strace": "strace 6"},
    }


def run(**kw):
    p = dict(test="write", method="memset", msg_size=64)
    p.update(kw)
    return Run(id="r0000-000000", hash="000000", params=resolve(p))


def test_ok():
    assert skip_reason(run(), host()) is None


def test_create_pages():
    assert "shm_open supports" in skip_reason(run(pages="2m"), host())
    assert "sysv supports" in skip_reason(run(create="sysv", pages="thp"), host())
    assert "hugetlbfs supports" in skip_reason(run(create="hugetlbfs", pages="4k"), host())


def test_huge_pages_needed():
    r = skip_reason(run(create="memfd", pages="1g", region_size=1 << 30), host())
    assert "1g huge pages" in r
    assert "not a multiple of 1g" in skip_reason(run(create="memfd", pages="1g"), host())  # 128 MiB default
    assert skip_reason(run(create="memfd", pages="2m"), host()) is None


def test_pwrite_needs_fd():
    for create, pages in (("anon_shared", "4k"), ("sysv", "4k"), ("memfd", "2m")):
        assert "pwrite needs" in skip_reason(run(method="pwrite", create=create, pages=pages), host())
    assert skip_reason(run(method="pwrite", create="memfd", pages="thp"), host()) is None


def test_avx512_missing():
    h = host()
    h["cpu"]["flags"]["avx512f"] = False
    assert skip_reason(run(method="avx512"), h) == "no AVX-512"


def test_sysv_hugetlb_group():
    assert "hugetlb_shm_group" in skip_reason(run(create="sysv", pages="2m"), host())
    assert skip_reason(run(create="sysv", pages="2m"), host(hugetlb_shm_group="1000")) is None


def test_mlock_limit():
    assert "RLIMIT_MEMLOCK" in skip_reason(run(prefault="mlock"), host())
    assert skip_reason(run(prefault="mlock"), host(memlock_bytes=None)) is None


def test_msg_size():
    assert "multiple of 64" in skip_reason(run(msg_size=96), host())


def test_latency():
    assert skip_reason(run(test="latency", buffer_size=1 << 20), host()) is None
    assert "pages" in skip_reason(run(test="latency", buffer_size=1 << 20, pages="1g"), host())
    assert "huge pages" in skip_reason(run(test="latency", buffer_size=2 << 30, pages="2m"), host())
