"""Needs the built binary (just build); skipped otherwise."""

import json
import subprocess

import pytest

from wbench import runner
from wbench.suite import METHODS, expand, load_suite

try:
    CORE = runner.core_binary()
except FileNotFoundError:
    CORE = None

needs_core = pytest.mark.skipif(CORE is None, reason="wbench-core not built")


@needs_core
def test_methods_match_core():
    core = json.loads(subprocess.run([CORE, "--methods"], capture_output=True, text=True, check=True).stdout)
    assert {m["name"] for m in core} == set(METHODS)


@needs_core
def test_core_skip_exit_code(tmp_path):
    r = subprocess.run([CORE, "--method", "memset", "--msg_size", "64", "--region_size", "4m", "--create", "shm_open",
                        "--pages", "2m", "--out", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 2
    assert json.loads(r.stdout)["status"] == "skipped"


@needs_core
def test_smoke_end_to_end(tmp_path):
    suite, text = load_suite(runner.REPO / "testsuites" / "smoke.yaml")
    lines = []
    d = runner.run_suite(runner.REPO / "testsuites/smoke.yaml", text, suite.name, expand(suite), suite.host.model_dump(),
                         tmp_path, None, False, lines.append)
    assert lines and all(l["status"] in ("ok", "skipped") for l in lines), lines
    assert (d / "runs.csv").exists() and (d / "runs.parquet").exists() and (d / "host.json").exists()
    assert all((p / "blocks.csv.gz").exists() for p in d.glob("r0*") if (p / "status").read_text() == "ok")
