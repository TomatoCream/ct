import copy
import functools
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import hostinv  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
MACHINES = ["amd-laptop", "intel-desktop", "vm", "arm-min"]


@functools.cache
def _collect(name: str):
    return hostinv.collect(src=hostinv.Sources(FIX / name))


@pytest.fixture
def inv():
    """inv(name) -> a fresh copy of the fixture machine's inventory."""
    return lambda name: copy.deepcopy(_collect(name))


@pytest.fixture
def fixture_copy(tmp_path):
    """A writable copy of a fixture tree."""
    import shutil

    def make(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(FIX / name, dst, symlinks=True)
        return dst

    return make
