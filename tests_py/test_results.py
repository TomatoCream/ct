import polars as pl
import pytest

from ct.results import aggregate_repeats, headline, passes_from_blocks


def blocks():
    rows = []
    # first touch: 2 blocks, slow, with faults; warmup 1; steady passes 2..4
    spec = [(0, "first_touch", 2000), (1, "warmup", 1000), (2, "steady", 1000), (3, "steady", 500), (4, "steady", 2000)]
    for pass_, phase, ns in spec:
        for b in range(2):
            rows.append(dict(run_id="r", repeat=0, **{"pass": pass_}, phase=phase, block=b, offset_bytes=b * 1000,
                             t_ns=0, ns=ns, bytes=1000, msgs=10, gb_per_s=1000 / ns, cycles=ns * 4, instructions=100,
                             llc_miss=8, dtlb_miss=2, page_faults=5 if phase == "first_touch" else None))
    return pl.DataFrame(rows)


def test_passes_from_blocks():
    ps = passes_from_blocks(blocks())
    assert [p["phase"] for p in ps] == ["first_touch", "warmup", "steady", "steady", "steady"]
    assert ps[0]["ns"] == 4000 and ps[0]["bytes"] == 2000 and ps[0]["page_faults"] == 10
    assert ps[2]["page_faults"] is None


def test_headline_median_and_phases_apart():
    h = headline(passes_from_blocks(blocks()))
    # steady gb/s per pass: 2000/2000=1.0, 2000/1000=2.0, 2000/4000=0.5
    assert h["gb_per_s_median"] == pytest.approx(1.0)
    assert h["gb_per_s_min"] == pytest.approx(0.5)
    assert h["gb_per_s_max"] == pytest.approx(2.0)
    assert h["ns_per_msg_median"] == pytest.approx(2000 / 20)
    assert h["ft_gb_per_s_median"] == pytest.approx(0.5)  # first touch only, not mixed in
    assert h["ft_page_faults"] == 10
    assert h["llc_miss_per_kib"] == pytest.approx(16 * 3 / (6000 / 1024))
    assert h["core_cycles_per_byte"] == pytest.approx(4.0)


def test_aggregate_repeats():
    a = aggregate_repeats([{"gb_per_s_min": 1, "gb_per_s_median": 2, "gb_per_s_max": 3, "truncated": False},
                           {"gb_per_s_min": 0.5, "gb_per_s_median": 4, "gb_per_s_max": 5, "truncated": True},
                           {"gb_per_s_min": 2, "gb_per_s_median": 3, "gb_per_s_max": 4, "truncated": False}])
    assert a["gb_per_s_min"] == 0.5 and a["gb_per_s_max"] == 5 and a["gb_per_s_median"] == 3 and a["truncated"]


def test_latency_rows():
    from ct.kinds import KINDS

    core = {"tsc_hz": 2.5e9, "huge_bytes": 0, "repeats": [
        {"repeat": 0, "hops": 1000, "ns": 5000, "tsc_cycles": 12500, "cycles": 25000, "dtlb_miss": 10, "llc_miss": None},
        {"repeat": 1, "hops": 1000, "ns": 4000, "tsc_cycles": 10000, "cycles": 20000, "dtlb_miss": 0, "llc_miss": None},
        {"repeat": 2, "hops": 1000, "ns": 6000, "tsc_cycles": 15000, "cycles": 30000, "dtlb_miss": 0, "llc_miss": None},
    ]}
    k = KINDS["latency"]
    agg = k.aggregate(k.repeat_rows(core))
    assert agg["ns_per_hop_min"] == pytest.approx(4.0)  # best of the repeats
    assert agg["ns_per_hop_median"] == pytest.approx(5.0)
    assert agg["ns_per_hop_max"] == pytest.approx(6.0)
    assert agg["core_cycles_per_hop"] == pytest.approx(25.0)
    assert agg["llc_miss_per_hop"] is None
