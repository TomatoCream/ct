"""CPU placement for the ring and c2c kinds (plan 004 §10).

Works on a topology dict (hostinv.topology() or a made-up one in tests):
  l3_groups: [[cpus]], smt_siblings: {cpu: [cpus]}, physical_cores_by_l3: [[first threads]].

Rules:
- only the first hardware thread of each core, except smt_sibling readers;
- never the agent's CPU, reserve_cpus, or (skip_first_core) the first core of each group, or their siblings;
- the SMT sibling of every used CPU stays idle (nothing else is placed on it);
- a run that doesn't fit is skipped with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class NoFit(Exception):
    """The run can't be placed on this host: the message is the skip reason."""


def _sib(topo: dict[str, Any]) -> dict[int, list[int]]:
    return {int(k): [int(x) for x in v] for k, v in topo.get("smt_siblings", {}).items()}


def _groups(topo: dict[str, Any]) -> list[list[int]]:
    """Physical cores (first thread) per L3 group, ascending."""
    pc = topo.get("physical_cores_by_l3")
    if pc:
        return [sorted(int(c) for c in g) for g in pc]
    sib = _sib(topo)
    out = []
    for g in topo.get("l3_groups") or [topo.get("cpus", [])]:
        seen: list[int] = []
        for c in sorted(g):
            first = min(sib.get(c, [c]))
            if first not in seen:
                seen.append(first)
        out.append(seen)
    return out


def group_of(topo: dict[str, Any], cpu: int) -> int | None:
    for i, g in enumerate(topo.get("l3_groups") or []):
        if cpu in [int(x) for x in g]:
            return i
    return None


def agent_cpu(topo: dict[str, Any], cfg: int | str = "auto") -> int:
    """auto = last physical core of the last L3 group."""
    if cfg != "auto":
        return int(cfg)
    groups = _groups(topo)
    return groups[-1][-1]


@dataclass
class Pool:
    """Free physical cores per L3 group; taking a core bans its siblings."""

    topo: dict[str, Any]
    reserved: set[int] = field(default_factory=set)
    skip_first_core: bool = True
    free: list[list[int]] = field(default_factory=list)
    used: set[int] = field(default_factory=set)

    def __post_init__(self) -> None:
        sib = _sib(self.topo)
        banned: set[int] = set()
        for r in self.reserved:
            banned.update(sib.get(r, [r]))
            banned.add(r)
        self.free = []
        for g in _groups(self.topo):
            cores = g[1:] if self.skip_first_core and len(g) > 1 else list(g)
            self.free.append([c for c in cores if c not in banned and not (set(sib.get(c, [c])) & banned)])

    @property
    def n_groups(self) -> int:
        return len(self.free)

    def take(self, group: int, n: int, what: str) -> list[int]:
        g = self.free[group]
        if len(g) < n:
            total = len(g) + sum(1 for c in self.used if group_of(self.topo, c) == group)
            raise NoFit(f"needs {n} more cores for {what} in L3 group {group}, host has {len(g)} free "
                        f"({total} usable in that group)")
        out, self.free[group] = g[:n], g[n:]
        self.used.update(out)
        return out


AERON_DRIVER_THREADS = {"dedicated": 3, "shared": 1, "shared_network": 2}


def driver_threads(p: dict[str, Any]) -> int:
    if not str(p.get("medium", "shm")).startswith("aeron"):
        return 0
    return AERON_DRIVER_THREADS.get(p.get("threading", "dedicated"), 3)


def place_ring(p: dict[str, Any], topo: dict[str, Any], host_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """CPUs for every writer, reader and driver thread of one ring run. Raises NoFit."""
    host_cfg = host_cfg or {}
    acpu = agent_cpu(topo, host_cfg.get("agent_cpu", "auto"))
    reserved = set(host_cfg.get("reserve_cpus", [])) | {acpu}
    pool = Pool(topo, reserved, bool(host_cfg.get("skip_first_core", True)))
    m, n = int(p.get("writers", 1)), int(p.get("readers", 1))
    nd = driver_threads(p)
    pl = p.get("placement", "same_l3")
    sib = _sib(topo)
    writers: list[int] = []
    readers: list[int] = []
    driver: list[int] = []
    if pl == "same_l3":
        writers = pool.take(0, m, "writers")
        readers = pool.take(0, n, "readers")
        driver = pool.take(0, nd, "the Aeron driver")
    elif pl == "cross_l3":
        if pool.n_groups < 2:
            raise NoFit("one L3 group")
        writers = pool.take(0, m, "writers")
        readers = pool.take(1, n, "readers")
        driver = pool.take(0, nd, "the Aeron driver")
    elif pl == "spread":
        g = pool.n_groups
        writers = [pool.take(i % g, 1, f"writer {i}")[0] for i in range(m)]
        readers = [pool.take((j + 1) % g, 1, f"reader {j}")[0] for j in range(n)]
        driver = pool.take(0, nd, "the Aeron driver")
    elif pl == "smt_sibling":
        if n > m:
            raise NoFit(f"smt_sibling needs readers <= writers ({n} > {m})")
        writers = pool.take(0, m, "writers")
        for j in range(n):
            w = writers[j % m]
            others = [c for c in sib.get(w, [w]) if c != w]
            if not others:
                raise NoFit("no SMT siblings (SMT off or not supported)")
            readers.append(others[0])
        driver = pool.take(0, nd, "the Aeron driver")
    elif pl == "explicit":
        writers = [int(c) for c in p.get("cpus_writers") or []]
        readers = [int(c) for c in p.get("cpus_readers") or []]
        driver = [int(c) for c in p.get("cpus_driver") or []]
        check_explicit(writers, readers, driver, m, n, nd, topo, reserved)
    else:
        raise NoFit(f"unknown placement {pl!r}")
    return {
        "writers": writers,
        "readers": readers,
        "driver": driver,
        "agent": acpu,
        "writer_l3": [group_of(topo, c) for c in writers],
        "reader_l3": [group_of(topo, c) for c in readers],
        "driver_l3": [group_of(topo, c) for c in driver],
    }


def check_explicit(writers: list[int], readers: list[int], driver: list[int], m: int, n: int, nd: int,
                   topo: dict[str, Any], reserved: set[int]) -> None:
    if len(writers) != m or len(readers) != n:
        raise NoFit(f"explicit: cpus_writers needs {m} CPUs and cpus_readers {n}")
    if nd and len(driver) < nd:
        raise NoFit(f"explicit: cpus_driver needs {nd} CPUs for the Aeron driver")
    allc = writers + readers + driver
    if len(set(allc)) != len(allc):
        raise NoFit("explicit: a CPU is used twice")
    sib = _sib(topo)
    known = {int(c) for g in topo.get("l3_groups", []) for c in g}
    for c in allc:
        if known and c not in known:
            raise NoFit(f"explicit: CPU {c} does not exist")
        if c in reserved or set(sib.get(c, [c])) & reserved:
            raise NoFit(f"explicit: CPU {c} is the agent's, reserved, or a sibling of one")


def place_c2c(p: dict[str, Any], topo: dict[str, Any], host_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """cpu_a / cpu_b for a pair, or the list of every physical core for a matrix. Raises NoFit."""
    host_cfg = host_cfg or {}
    pl = p.get("placement", "same_l3")
    if pl == "matrix":
        cpus = [c for g in _groups(topo) for c in g]
        return {"cpus": cpus}
    pool = Pool(topo, set(host_cfg.get("reserve_cpus", [])), bool(host_cfg.get("skip_first_core", True)))
    sib = _sib(topo)
    if pl == "same_l3":
        a, b = pool.take(0, 2, "the pair")
    elif pl == "cross_l3":
        if pool.n_groups < 2:
            raise NoFit("one L3 group")
        a = pool.take(0, 1, "cpu_a")[0]
        b = pool.take(1, 1, "cpu_b")[0]
    elif pl == "smt_sibling":
        a = pool.take(0, 1, "cpu_a")[0]
        others = [c for c in sib.get(a, [a]) if c != a]
        if not others:
            raise NoFit("no SMT siblings (SMT off or not supported)")
        b = others[0]
    else:
        raise NoFit(f"unknown c2c placement {pl!r}")
    return {"cpu_a": a, "cpu_b": b, "l3_a": group_of(topo, a), "l3_b": group_of(topo, b)}
