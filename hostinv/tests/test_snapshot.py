from conftest import FIX

import hostinv
from hostinv.snapshot import drift


def base():
    return {"governor": "performance", "boost": True, "epp": "performance", "thp": "madvise", "smt_control": "on",
            "on_ac": True, "platform_profile": "performance", "loadavg": [0.5, 0.5, 0.5],
            "temps_c": {"k10temp.Tctl": 60.0}, "throttle": 0, "hugepages_free": {"2048kB": 520}}


def test_no_drift():
    assert drift(base(), base()) == []


def test_unplugged_and_boost():
    now = base() | {"on_ac": False, "boost": False}
    assert drift(base(), now) == ["boost-changed", "on_ac-changed"]


def test_load_temp_throttle_hugepages():
    now = base() | {"loadavg": [1.8, 0.6, 0.5], "temps_c": {"k10temp.Tctl": 97.0}, "throttle": 2,
                    "hugepages_free": {"2048kB": 10}}
    assert drift(base(), now, hugepages_needed={"2048kB": 512}) == ["load-rose", "temp-high", "throttled",
                                                                    "hugepages-low-2048kB"]


def test_temp_limit_configurable():
    now = base() | {"temps_c": {"x": 85.0}}
    assert drift(base(), now, temp_limit_c=80) == ["temp-high"]


def test_fixture_snapshot():
    s = hostinv.snapshot(cpus=[0], src=hostinv.Sources(FIX / "intel-desktop"))
    assert s["governor"] == "powersave" and s["boost"] is False
    assert s["cpu_khz"]["0"] == 4200000 and s["cpu_khz"]["max"] == 4200000
    assert s["temps_c"] == {"coretemp.Package id 0": 45.0}
    assert s["throttle"] == 3
    assert s["loadavg"] == [0.1, 0.2, 0.3]
    assert hostinv.model.Snapshot.model_validate(s)
