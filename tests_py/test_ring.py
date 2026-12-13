"""Plan 004 (kinds ring + c2c): placement, expansion, run ids, histograms, agent protocol."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from ct import hist
from ct import placement as plc
from ct.agent import Agent, AgentClient, AgentError
from ct.kinds.ring import geometry, subscriptions
from ct.plan import skip_reason
from ct.suite import Run, Suite, expand, resolve

# ---------------------------------------------------------------- made-up topologies


def topo(groups: list[list[int]], smt: int | None) -> dict:
    """groups of physical cores; smt = offset of the sibling thread (None = SMT off)."""
    sib: dict[int, list[int]] = {}
    l3 = []
    for g in groups:
        cpus = list(g)
        for c in g:
            if smt is not None:
                sib[c] = [c, c + smt]
                sib[c + smt] = [c, c + smt]
                cpus.append(c + smt)
            else:
                sib[c] = [c]
        l3.append(sorted(cpus))
    return {"l3_groups": l3, "smt_siblings": sib, "physical_cores_by_l3": [sorted(g) for g in groups]}


TOPOS = {
    "zen_2ccd": topo([list(range(8)), list(range(8, 16))], 16),
    "intel_1l3_pe": topo([list(range(14))], None) | {"smt_siblings": {**{c: [c, c + 14] for c in range(6)},
                                                                         **{c + 14: [c, c + 14] for c in range(6)},
                                                                         **{c: [c] for c in range(6, 14)}},
                                                        "l3_groups": [list(range(20))]},
    "xeon_2socket": topo([list(range(24)), list(range(24, 48))], 48),
    "epyc_8ccd": topo([list(range(i * 8, i * 8 + 8)) for i in range(8)], 64),
    "graviton": topo([list(range(64))], None),
}


def ring_params(**kw):
    from ct.suite import Params

    p = {"test": "ring"}
    p.update(kw)
    return resolve(Params.model_validate(p).model_dump(exclude_none=True))


@pytest.mark.parametrize("name", list(TOPOS))
@pytest.mark.parametrize("pl", ["same_l3", "cross_l3", "spread", "smt_sibling"])
@pytest.mark.parametrize("mn", [(1, 1), (2, 2), (1, 4), (4, 4)])
def test_placement_invariants(name, pl, mn):
    t = TOPOS[name]
    m, n = mn
    p = ring_params(placement=pl, writers=m, readers=n)
    try:
        out = plc.place_ring(p, t, {})
    except plc.NoFit as e:
        reason = str(e)
        if pl == "cross_l3" and len(t["l3_groups"]) == 1:
            assert reason == "one L3 group"
        return
    used = out["writers"] + out["readers"] + out["driver"]
    assert len(used) == len(set(used)), "a CPU is used twice"
    agent = out["agent"]
    sib = {int(k): v for k, v in t["smt_siblings"].items()}
    assert agent not in used and not (set(sib.get(agent, [])) & set(used)), "agent CPU or its sibling used"
    firsts = {g[0] for g in t["physical_cores_by_l3"]}
    assert not (firsts & set(out["writers"] + out["driver"])), "first core of a group used"
    if pl != "smt_sibling":
        assert not (firsts & set(out["readers"]))
        for c in used:  # siblings of used CPUs stay idle
            assert not ((set(sib.get(c, [c])) - {c}) & set(used))
    groups = [plc.group_of(t, c) for c in out["writers"]]
    if pl in ("same_l3", "cross_l3", "smt_sibling"):
        assert set(groups) == {0}
    if pl == "same_l3":
        assert {plc.group_of(t, c) for c in out["readers"]} == {0}
    if pl == "cross_l3":
        assert {plc.group_of(t, c) for c in out["readers"]} == {1}
    if pl == "smt_sibling":
        for j, r in enumerate(out["readers"]):
            assert r in sib[out["writers"][j % m]] and r != out["writers"][j % m]


def test_placement_zen_exact():
    t = TOPOS["zen_2ccd"]
    out = plc.place_ring(ring_params(placement="cross_l3"), t, {})
    assert out["writers"] == [1] and out["readers"] == [9] and out["agent"] == 15
    assert plc.place_ring(ring_params(placement="smt_sibling"), t, {})["readers"] == [17]
    # skip_first_core: false allows CPU 0
    assert plc.place_ring(ring_params(placement="same_l3"), t, {"skip_first_core": False})["writers"] == [0]


def test_placement_doesnt_fit():
    t = TOPOS["zen_2ccd"]
    with pytest.raises(plc.NoFit, match="needs 4 more cores for readers in L3 group 0"):
        plc.place_ring(ring_params(placement="same_l3", writers=4, readers=4), t, {})
    with pytest.raises(plc.NoFit, match="smt_sibling needs readers <= writers"):
        plc.place_ring(ring_params(placement="smt_sibling", readers=2), t, {})
    with pytest.raises(plc.NoFit, match="no SMT siblings"):
        plc.place_ring(ring_params(placement="smt_sibling"), TOPOS["graviton"], {})


def test_explicit_validation():
    t = TOPOS["zen_2ccd"]
    ok = plc.place_ring(ring_params(placement="explicit", cpus_writers=[2], cpus_readers=[3]), t, {})
    assert ok["writers"] == [2] and ok["readers"] == [3]
    with pytest.raises(plc.NoFit, match="used twice"):
        plc.place_ring(ring_params(placement="explicit", cpus_writers=[2], cpus_readers=[2]), t, {})
    with pytest.raises(plc.NoFit, match="agent's, reserved"):
        plc.place_ring(ring_params(placement="explicit", cpus_writers=[15], cpus_readers=[3]), t, {})
    with pytest.raises(plc.NoFit, match="agent's, reserved"):
        plc.place_ring(ring_params(placement="explicit", cpus_writers=[4], cpus_readers=[3]), t, {"reserve_cpus": [20]})


def test_saved_real_host():
    """This machine's topology through hostinv (placement must work on whatever it is)."""
    import hostinv

    t = hostinv.topology()
    out = plc.place_ring(ring_params(), t, {})
    assert out["writers"] and out["readers"]


# ---------------------------------------------------------------- expansion, ids


def suite(groups, defaults=None):
    return Suite.model_validate({"name": "t", "defaults": defaults or {"test": "ring"}, "groups": groups})


def test_when_submatrix_and_dropped_keys():
    s = suite([{"name": "a", "matrix": {"commit": ["slot", "batch"]}, "when": {"commit": {"batch": {"batch": [8, 64]}}}},
               {"name": "m", "matrix": {"medium": ["shm", "uws"], "batch": [8]},
                "when": {"medium": {"uws": {"ws_batch": [1, 64]}}}}])
    runs = expand(s)
    keys = [(r.params.get("medium"), r.params.get("commit"), r.params.get("batch"), r.params.get("ws_batch")) for r in runs]
    assert ("shm", "slot", None, None) in keys  # batch dropped with commit slot
    assert ("shm", "batch", 8, None) in keys and ("shm", "batch", 64, None) in keys
    assert ("uws", None, None, 1) in keys and ("uws", None, None, 64) in keys  # ring keys dropped on uws
    assert len(runs) == len({r.hash for r in runs}) == 5
    shared = [r for r in runs if r.params.get("commit") == "slot"]
    assert shared[0].groups == ["a", "m"]  # dedup across groups (batch 8 dropped -> same run)


def test_when_matches_default_value():
    s = suite([{"name": "a", "matrix": {"msg_size": [64]}, "when": {"medium": {"shm": {"framing": ["inline", "separate"]}}}}])
    assert len(expand(s)) == 2


def test_repeats_are_runs():
    runs = expand(suite([{"name": "a", "matrix": {"msg_size": [64]}}], {"test": "ring", "repeats": 3}))
    assert [r.params.get("repeat") for r in runs] == [None, 1, 2]
    one = expand(suite([{"name": "a", "matrix": {"msg_size": [64]}}], {"test": "ring"}))
    assert one[0].hash == runs[0].hash  # repeat 0 keeps its id when repeats grows


def test_run_id_stable_with_default_keys():
    a = expand(suite([{"name": "a", "matrix": {"msg_size": [64, 4096]}}]))
    b = expand(suite([{"name": "a", "matrix": {"msg_size": [64, 4096]}}],
                     {"test": "ring", "commit": "slot", "ring_bytes": "128m", "medium": "shm", "fill": "memset"}))
    assert [r.id for r in a] == [r.id for r in b]


def test_window_sets_aeron_term_and_uws_backpressure():
    p = ring_params(medium="aeron_ipc", window="16m")
    assert p["term_length"] == 32 << 20 and p["socket_buf"] >= 16 << 20
    assert geometry(p)["window_bytes"] == 16 << 20
    assert ring_params(medium="uws", window="1m")["ws_max_backpressure"] == 1 << 20
    g = geometry(ring_params(window="64k"))
    assert g["window_slots"] == 1024 and g["buffer_bytes"] == 128 << 20


def test_geometry():
    g = geometry(ring_params(msg_size=64))
    assert g["slot_bytes"] == 64 and g["lines_per_msg"] == 1 and g["slot_count"] == 2 << 20
    g = geometry(ring_params(msg_size=64, framing="separate"))
    assert g["slot_bytes"] == 128 and g["lines_per_msg"] == 2 and g["framing_bytes"] == 16
    g = geometry(ring_params(msg_size=192, ring_bytes="96m"))
    assert g["slot_count"] == (96 << 20) // 192  # not a power of two: fine


def test_subscriptions():
    assert subscriptions(ring_params(writers=2, readers=2)) == {0: [0, 1], 1: [0, 1]}
    assert subscriptions(ring_params(writers=2, readers=2, subscribe={0: [1], 1: [0, 1]})) == {0: [1], 1: [0, 1]}


def host_facts():
    return {"cpu": {"flags": {"constant_tsc": True, "nonstop_tsc": True}}, "build": {"media": ["shm"]},
            "topology": TOPOS["zen_2ccd"],
            "memory": {"hugepages": {"2048kB": {"nr": 0, "free": 0}}, "thp_shmem_enabled": "always [advise] never"}}


def test_skip_reasons():
    def run(**kw):
        return Run(id="r", hash="h", params=ring_params(**kw))

    h = host_facts()
    assert skip_reason(run(), h) is None
    assert "not built" in skip_reason(run(medium="aeron_ipc"), h)
    assert "not implemented" in skip_reason(run(policy="overwrite"), h)
    assert "slot_align >= 32" in skip_reason(run(slot_align=16), h)
    assert "huge pages" in skip_reason(run(pages="2m"), h)
    assert "needs" in skip_reason(run(writers=4, readers=4), h)
    h1 = dict(h, topology=TOPOS["graviton"])
    assert skip_reason(run(placement="cross_l3"), h1) == "one L3 group"
    h2 = dict(h, cpu={"flags": {"constant_tsc": True, "nonstop_tsc": False}})
    assert "nonstop_tsc" in skip_reason(run(), h2)


def test_c2c_kind():
    r = Run(id="r", hash="h", params=resolve({"test": "c2c", "placement": "cross_l3", "lines": 16, "round_trips": 0}))
    assert skip_reason(r, host_facts()) is None
    assert "c2c placement" in skip_reason(Run(id="r", hash="h", params=resolve({"test": "c2c", "placement": "spread"})),
                                          host_facts())


# ---------------------------------------------------------------- histograms


def test_hist_merge_and_quantiles(tmp_path):
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("low_ns,high_ns,count\n10,10,5\n20,20,5\n")
    b.write_text("low_ns,high_ns,count\n20,20,5\n1000,1015,5\n")
    m = hist.merge([hist.read(a), hist.read(b)])
    assert hist.count(m) == 20 and m[(20, 20)] == 10
    assert hist.quantile(m, 0.5) == 20 and hist.quantile(m, 0.25) == 10 and hist.quantile(m, 1.0) == 1007.5
    s = hist.summary(m, "e2e", ["count", "p50", "p999", "max"])
    assert s == {"e2e_count": 20, "e2e_p50": 20, "e2e_p999": 1007.5, "e2e_max": 1015.0}
    hist.write(m, tmp_path / "m.csv")
    assert hist.read(tmp_path / "m.csv") == m


# ---------------------------------------------------------------- agent protocol


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def agent(tmp_path):
    port = free_port()
    a = Agent(port=port, work_dir=tmp_path / "agent", binary="/bin/true")
    t = threading.Thread(target=a.serve, daemon=True)
    t.start()
    import time

    for _ in range(100):
        try:
            c = AgentClient("127.0.0.1", port)
            break
        except OSError:
            time.sleep(0.02)
    yield c
    c.request("shutdown")
    c.close()


def test_agent_hello_and_errors(agent):
    h = agent.request("hello")
    assert h["protocol"] == 1 and h["ok"]
    with pytest.raises(AgentError, match="no prepared run"):
        agent.request("start", "r0001-000000")
    with pytest.raises(AgentError, match="unknown op"):
        agent.request("nope", "x")


def test_agent_run_id_mismatch(agent):
    """A reply for another run id is never taken for the current run."""
    agent.f.write(json.dumps({"op": "hello", "run_id": "old"}) + "\n")
    agent.f.flush()
    with pytest.raises(AgentError, match="reply for run 'old'"):
        agent.request("hello", "new")
    assert json.loads(agent.f.readline())["run_id"] == "new"  # drain the late reply


def test_agent_worker_lifecycle(tmp_path):
    """prepare -> READY, start -> START line, wait -> DONE, cleanup removes shm files and leftovers."""
    script = tmp_path / "w.sh"
    script.write_text("#!/bin/sh\necho 'READY {\"cpu\":0}'\nread line\necho \"DONE {\\\"status\\\":\\\"ok\\\",\\\"got\\\":\\\"$line\\\"}\"\n")
    script.chmod(0o755)
    port = free_port()
    a = Agent(port=port, work_dir=tmp_path / "agent", binary=str(script))
    threading.Thread(target=a.serve, daemon=True).start()
    import time

    time.sleep(0.2)
    c = AgentClient("127.0.0.1", port)
    shm = Path("/dev/shm") / "ct-r9999-test-w0"
    shm.write_text("x")
    try:
        prep = c.request("prepare", "r9999-test", workers=[{"name": "w0", "role": "writer", "cpu": 0, "args": []}],
                         phases=[["w0"]], ready_timeout_s=10)
        assert prep["ready"]["w0"] == {"cpu": 0}
        c.request("start", "r9999-test", delay_ms=10)
        res = c.request("wait", "r9999-test", wait_s=10)
        assert res["done"]["w0"]["status"] == "ok" and res["done"]["w0"]["got"].startswith("START ")
        col = c.request("collect", "r9999-test")
        assert col["tar_b64"]
        cl = c.request("cleanup", "r9999-test", shm_prefixes=["/dev/shm/ct-r9999-test-"])
        assert str(shm) in cl["removed"] and cl["left"] == []
    finally:
        shm.unlink(missing_ok=True)
        c.request("shutdown")
        c.close()
