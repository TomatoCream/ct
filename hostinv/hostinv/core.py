"""collect / save / load / topology / capture_fixture."""

from __future__ import annotations

import functools
import io
import json
import logging
import re
import tarfile
import time
from pathlib import Path
from typing import Any

from . import __version__, redact
from .checks import check
from .collectors import collectors
from .collectors import topology as topo_mod
from .hashing import hashes
from .model import SCHEMA, Inventory
from .snapshot import snapshot
from .sources import Sources, is_unavailable, unavailable

log = logging.getLogger("hostinv")
RAW_MAX = 256 << 10  # per raw file
SYSFS_MAX_FILE = 64 << 10


def collect(self_test: bool = False, self_test_cpu: int | None = None, src: Sources | None = None,
            sudo: bool | None = None, redact_output: bool = True, needs: dict[str, Any] | None = None) -> Inventory:
    """Everything about this machine. Never raises because of the machine."""
    src = src or Sources(sudo=sudo)
    sections: dict[str, Any] = {}
    rules: dict[str, Any] = {}
    timings: dict[str, float] = {}
    for c in collectors():
        t0 = time.monotonic()
        try:
            body = c.fn(src)
        except Exception as e:  # noqa: BLE001  one collector failing must not stop the rest
            log.exception("collector %s failed", c.section)
            body = unavailable(f"collector error: {type(e).__name__}: {e}")
        timings[c.section] = round(time.monotonic() - t0, 4)
        sections[c.section] = redact.obj(body) if redact_output else body
        rules[c.section] = {"category": c.category, "rules": [list(r) for r in c.rules]}
    ident = sections.get("identity", {})
    host = ident.get("hostname") if isinstance(ident, dict) else None
    host = host if isinstance(host, str) else "unknown-host"
    st: dict[str, Any]
    if self_test:
        from . import selftest

        cpu = self_test_cpu if self_test_cpu is not None else selftest.default_cpu(sections.get("topology", {}))
        st = selftest.run(cpu)
    else:
        st = unavailable("not run (collect --self-test)")
    inv = Inventory(
        schema=SCHEMA,
        host=host,
        collected_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        hostinv_version=__version__,
        hashes=hashes(sections, rules),
        sections=sections,
        state=snapshot(src=src),
        self_test=st,
        rules=rules,
    )
    inv.checks = check(inv, needs)
    inv._raw = {n: (redact.text(t, ips) if redact_output else t) for n, (t, ips) in src.raw.items()}  # type: ignore[attr-defined]
    inv._timings = timings  # type: ignore[attr-defined]
    return inv


def dumps(inv: Inventory | dict[str, Any]) -> str:
    d = inv.to_json() if isinstance(inv, Inventory) else inv
    return json.dumps(d, indent=2, sort_keys=True, default=str) + "\n"


def save(inv: Inventory, out_dir: str | Path, sysfs_tar: bool = False) -> Path:
    """<dir>/<host>.json, <dir>/<host>.raw/, optional <dir>/<host>.sysfs.tar.xz."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{inv.host}.json"
    p.write_text(dumps(inv))
    raw = getattr(inv, "_raw", None) or {}
    if raw:
        rd = out / f"{inv.host}.raw"
        rd.mkdir(exist_ok=True)
        for old in rd.glob("*"):
            old.unlink()
        for name, text in sorted(raw.items()):
            if len(text) > RAW_MAX:
                text = text[:RAW_MAX] + f"\n[hostinv: truncated at {RAW_MAX} bytes]\n"
            (rd / name).write_text(text)
    if sysfs_tar:
        sysfs_tarball(out / f"{inv.host}.sysfs.tar.xz")
    return p


def sysfs_tarball(path: Path, roots: tuple[str, ...] = ("/sys/devices/system/cpu", "/sys/devices/system/node")) -> None:
    with tarfile.open(path, "w:xz") as tar:
        for root in roots:
            for f in Path(root).rglob("*"):
                s = str(f)
                if "/cpufreq/stats/" in s or f.is_symlink() or not f.is_file():
                    continue
                try:
                    data = f.read_bytes()[: SYSFS_MAX_FILE + 1]
                except OSError:
                    continue
                if len(data) > SYSFS_MAX_FILE:
                    continue
                ti = tarfile.TarInfo(s.lstrip("/"))
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))


def load(path: str | Path) -> Inventory:
    d = json.loads(Path(path).read_text())
    v = d.get("schema")
    if v != SCHEMA:
        raise ValueError(f"{path}: schema {v!r}, this hostinv reads schema {SCHEMA}; use a matching hostinv")
    return Inventory.model_validate(d)


@functools.lru_cache(maxsize=1)
def _topology_live() -> dict[str, Any]:
    return topo_mod.collect(Sources(sudo=False))


def topology(src: Sources | None = None) -> dict[str, Any]:
    """L3 groups, SMT siblings, physical cores per L3, NUMA: cached per process."""
    return _topology_live() if src is None else topo_mod.collect(src)


# ------------------------------------------------------------------ fixtures

SKIP_CAPTURE = re.compile(r"^/proc/[0-9]+/")


def capture_fixture(out_dir: str | Path, name: str) -> Path:
    """Copy the subset of this machine that collect() reads, redacted, into a fixture tree."""
    import socket

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    real = socket.gethostname()
    facts: dict[str, Any] = {}

    def anon(text: str) -> str:  # the real host name also hides in paths (nixos-system-<host>-...)
        return text.replace(real, name) if real else text
    exists: set[str] = set()

    def put(p: str, data: bytes) -> None:
        fp = out / p.lstrip("/")
        if fp.is_dir():
            return
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)

    def rec(kind: str, key: str, value: Any) -> None:
        if kind == "file":
            if SKIP_CAPTURE.match(key):
                return
            text = value
            if key == "/proc/self/mountinfo":  # only what memory() uses: no home paths
                text = "\n".join(ln for ln in text.splitlines() if " - hugetlbfs " in ln or " /dev/shm " in ln)
            elif key == "/proc/cpuinfo":  # collectors read the first CPU only
                text = text.split("\n\n")[0]
            put(key, anon(redact.text(text)).encode() + b"\n")
        elif kind == "bytes":
            if key == "/proc/config.gz":  # keep only the options os.kernel_config() reads
                import gzip

                from .collectors.os import KCONFIG

                lines = gzip.decompress(value).decode(errors="replace").splitlines()
                value = gzip.compress(("\n".join(ln for ln in lines if KCONFIG.match(ln)) + "\n").encode(), mtime=0)
            put(key, value)
        elif kind == "cmd":
            put(f"/cmd/{key}", anon(redact.text(value, ips=True)).encode())
        elif kind == "cmdfail":
            put(f"/cmd/{key}", f"#{value}\n".encode())
        elif kind == "link":
            put(f"{key}.readlink", anon(value).encode())
        elif kind == "exists" and value:
            exists.add(key)
        elif kind == "fact":
            facts[key] = value

    src = Sources(sudo=False)
    src.recorder = rec
    collect(src=src)
    for e in sorted(exists):
        fp = out / e.lstrip("/")
        if not fp.exists() and not Path(str(fp) + ".readlink").exists():
            fp.mkdir(parents=True, exist_ok=True)
    facts["hostname"] = name
    if isinstance(facts.get("uname"), dict):
        facts["uname"]["nodename"] = name
    (out / "facts.json").write_text(json.dumps(facts, indent=2, sort_keys=True, default=str) + "\n")
    return out


def unavailable_sections(inv: Inventory) -> list[str]:
    return [k for k, v in inv.sections.items() if is_unavailable(v)]
