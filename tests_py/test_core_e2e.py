"""Needs the built binary (just build); skipped otherwise."""

import json
import os
import subprocess

import pytest

from ct import runner
from ct.suite import METHODS, expand, load_suite

try:
    CORE = runner.core_binary()
except FileNotFoundError:
    CORE = None

needs_core = pytest.mark.skipif(CORE is None, reason="ct-core not built")


@needs_core
def test_methods_match_core():
    core = json.loads(subprocess.run([CORE, "--methods"], capture_output=True, text=True, check=True).stdout)
    assert {m["name"] for m in core} == set(METHODS)


@needs_core
def test_core_skip_exit_code(tmp_path):
    r = subprocess.run([CORE, "--test", "write", "--method", "memset", "--msg_size", "64", "--region_size", "4m", "--create", "shm_open",
                        "--pages", "2m", "--out", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 2
    assert json.loads(r.stdout)["status"] == "skipped"


@needs_core
def test_smoke_end_to_end(tmp_path):
    suite, text = load_suite(runner.REPO / "testsuites" / "000_mix_smoke.yaml")
    lines = []
    d = runner.run_suite(runner.REPO / "testsuites/000_mix_smoke.yaml", text, suite.name, expand(suite), suite.host.model_dump(),
                         tmp_path, None, False, lines.append)
    assert lines and all(l["status"] in ("ok", "skipped") for l in lines), lines
    assert (d / "runs.csv").exists() and (d / "runs.parquet").exists() and (d / "host.json").exists()
    for p in d.glob("r0*"):
        rj = json.loads((p / "run.json").read_text())
        if rj["status"] == "ok" and rj["test"] == "write":
            assert (p / "blocks.csv.gz").exists()
    assert {l["test"] for l in lines} == {"write", "latency", "ring", "c2c"}
    # ring (plan 004): every shm run ok, its files there, no page faults while measuring, identity holds
    ring_ok = 0
    for p in d.glob("r0*"):
        rj = json.loads((p / "run.json").read_text())
        if rj["test"] == "ring" and rj["params"]["medium"] == "shm":
            assert rj["status"] == "ok", (p.name, rj.get("reason"))
            for f in ("timeseries.csv", "hist_e2e.csv", "hist_transit.csv", "hist_wait.csv", "hist_lag.csv", "workers.json"):
                assert (p / f).exists(), f
            row = rj["core"]["repeats"][0]
            assert row["writer_minflt"] == 0 and row["reader_minflt"] == 0, (p.name, row["writer_minflt"], row["reader_minflt"])
            assert row["identity_ok"], (p.name, row["identity_err_ns"])
            assert row["lost"] == 0 and row["corrupt"] == 0
            assert rj["cleanup"]["left"] == []
            ring_ok += 1
        if rj["test"] == "c2c":
            assert rj["status"] == "ok", (p.name, rj.get("reason"))
    assert ring_ok >= 4
    assert not [f for f in os.listdir("/dev/shm") if f.startswith("ct-r0")]
    # machine inventory + a snapshot around every run
    hosts = list((d / "hosts").glob("*.json"))
    assert len(hosts) == 1
    inv = json.loads(hosts[0].read_text())
    assert inv["schema"] == 1 and set(inv["hashes"]) >= {"hardware", "settings", "all"}
    assert "ct-core" in inv["sections"]  # ct registers its build as a software collector
    for p in d.glob("r0*"):
        rj = json.loads((p / "run.json").read_text())
        if rj["status"] == "ok":
            hi = rj["hostinv"]
            assert hi["hashes"] == inv["hashes"] and isinstance(hi["drift"], list)
            assert set(hi["snapshots"]) == {"prepare", "end"}


@needs_core
def test_core_tests_match_kinds():
    from ct.kinds import KINDS

    core = json.loads(subprocess.run([CORE, "--tests"], capture_output=True, text=True, check=True).stdout)
    assert [k["name"] for k in core] == list(KINDS)


@needs_core
def test_core_latency(tmp_path):
    r = subprocess.run([CORE, "--test", "latency", "--buffer_size", "64k", "--hops", "100000", "--repeats", "2",
                        "--perf", "off", "--out", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["status"] == "ok" and len(d["repeats"]) == 2 and d["repeats"][0]["ns"] > 0
