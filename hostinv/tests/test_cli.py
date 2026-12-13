import json

import pytest
from conftest import FIX
from typer.testing import CliRunner

import hostinv
from hostinv.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def root(monkeypatch):
    monkeypatch.setenv("HOSTINV_ROOT", str(FIX / "intel-desktop"))


def test_show_json():
    r = runner.invoke(app, ["show", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["host"] == "intel-desktop"


def test_show_section():
    r = runner.invoke(app, ["show", "--section", "frequency", "--json"])
    assert json.loads(r.output)["boost"] is False


def test_collect_and_diff(tmp_path, monkeypatch):
    assert runner.invoke(app, ["collect", "--out", str(tmp_path / "a")]).exit_code == 0
    monkeypatch.setenv("HOSTINV_ROOT", str(FIX / "vm"))
    assert runner.invoke(app, ["collect", "--out", str(tmp_path / "b")]).exit_code == 0
    a, b = tmp_path / "a/intel-desktop.json", tmp_path / "b/vm.json"
    assert runner.invoke(app, ["diff", str(a), str(a)]).exit_code == 0
    r = runner.invoke(app, ["diff", str(a), str(b), "--json"])
    assert r.exit_code == 3
    assert any(e["severity"] == "breaking" for e in json.loads(r.output))


def test_check_needs(tmp_path):
    needs = tmp_path / "needs.yaml"
    needs.write_text("hugepages_2m: 520\n")
    r = runner.invoke(app, ["check", "--needs", str(needs)])
    assert r.exit_code == 1 and "no-hugepages" in r.output
    assert runner.invoke(app, ["check"]).exit_code == 0


def test_snapshot_and_topology():
    r = runner.invoke(app, ["snapshot", "--cpus", "0"])
    assert json.loads(r.output)["cpu_khz"]["0"] == 4200000
    assert runner.invoke(app, ["topology"]).exit_code == 0


def test_api_exports():
    for name in ("collect", "save", "load", "snapshot", "drift", "diff", "check", "register", "register_check",
                 "topology", "compatible"):
        assert callable(getattr(hostinv, name))
