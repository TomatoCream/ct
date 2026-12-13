"""hostinv: machine inventory for benchmarks.

    import hostinv
    topo = hostinv.topology()                      # cached; for CPU placement
    inv  = hostinv.collect()                       # -> Inventory
    hostinv.save(inv, "results/suite/hosts")       # <host>.json + <host>.raw/
    snap = hostinv.snapshot(cpus=[3])              # every run: cheap
    hostinv.drift(inv.state, snap)                 # ["boost-changed", ...]
    hostinv.diff(inv, hostinv.load(path))          # -> list[DiffEntry]
    hostinv.check(inv, needs={"hugepages_2m": 520})
"""

__version__ = "0.1.0"

from .checks import check, register_check  # noqa: E402
from .collectors import register, unregister  # noqa: E402
from .core import capture_fixture, collect, dumps, load, save, topology  # noqa: E402
from .diff import compatible, diff, exit_code  # noqa: E402
from .model import Check, DiffEntry, Inventory  # noqa: E402
from .snapshot import drift, snapshot  # noqa: E402
from .sources import Sources  # noqa: E402

__all__ = ["Check", "DiffEntry", "Inventory", "Sources", "capture_fixture", "check", "collect", "compatible", "diff",
           "drift", "dumps", "exit_code", "load", "register", "register_check", "save", "snapshot", "topology",
           "unregister"]
