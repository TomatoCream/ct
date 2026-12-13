"""On the real machine (skipped unless -m live)."""

import time

import pytest

import hostinv


@pytest.mark.live
def test_collect_live_fast_and_valid(monkeypatch):
    monkeypatch.setenv("HOSTINV_SUDO", "0")
    t0 = time.monotonic()
    inv = hostinv.collect()
    assert time.monotonic() - t0 < 3.0
    hostinv.Inventory.model_validate(inv.to_json())
    t0 = time.monotonic()
    hostinv.snapshot(cpus=[0])
    assert time.monotonic() - t0 < 0.05
