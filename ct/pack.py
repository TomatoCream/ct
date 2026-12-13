"""ct pack: results packaged into one self-contained, checksummed archive.

<name>.tar.xz
  <name>/README.org          what is inside, how to verify, look and reproduce
  <name>/PACKAGE.json        git commit, suites, run counts, host inventory hashes
  <name>/MANIFEST.sha256     sha256 of every other file (sha256sum -c MANIFEST.sha256)
  <name>/results/<suite>/    testsuite.yaml, hosts/<host>.json (+ .raw/), runs.csv/parquet, run folders
  <name>/source/             the ct source as run: the work tree (tracked + untracked, not ignored), no results/
  <name>/source/UNCOMMITTED.diff   when the work tree was dirty: what differs from the commit (for reference)
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SKIP_DEFAULT = re.compile(r"(^|/)(blocks\.csv(\.gz)?|perf\.data(\.old)?)$")


def _git(*args: str) -> str | None:
    r = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, check=False)
    return r.stdout.decode(errors="replace").strip() if r.returncode == 0 else None


def _counts(suite_dir: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    for st in suite_dir.glob("r[0-9]*-*/status"):
        k = st.read_text().split(":")[0].strip()
        out[k] = out.get(k, 0) + 1
    return out


def _hosts(suite_dir: Path) -> list[dict[str, Any]]:
    out = []
    for f in sorted((suite_dir / "hosts").glob("*.json")):
        d = json.loads(f.read_text())
        out.append({"host": d.get("host"), "collected_at": d.get("collected_at"), "hashes": d.get("hashes"),
                    "checks": [c["id"] for c in d.get("checks", []) if c.get("level") != "info"]})
    return out


class _Tar:
    def __init__(self, path: Path, prefix: str) -> None:
        self.tar = tarfile.open(path, "w:xz")  # noqa: SIM115  closed in close()
        self.prefix = prefix
        self.sums: list[tuple[str, str]] = []
        self.mtime = time.time()

    def add(self, rel: str, data: bytes, manifest: bool = True) -> None:
        ti = tarfile.TarInfo(f"{self.prefix}/{rel}")
        ti.size = len(data)
        ti.mtime = int(self.mtime)
        ti.mode = 0o644
        self.tar.addfile(ti, io.BytesIO(data))
        if manifest:
            self.sums.append((hashlib.sha256(data).hexdigest(), rel))

    def close(self) -> None:
        self.tar.close()


def pack(suite_dirs: list[Path], out_dir: Path, with_blocks: bool = False, with_perf: bool = False,
         with_source: bool = True, name: str | None = None) -> tuple[Path, dict[str, Any]]:
    commit = _git("rev-parse", "HEAD") or "unknown"
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    hosts = sorted({h["host"] for d in suite_dirs for h in _hosts(d) if h.get("host")}) or ["unknown-host"]
    stamp = time.strftime("%Y%m%d-%H%M")
    if name is None:
        name = f"ct-{'+'.join(d.name for d in suite_dirs)}-{'+'.join(hosts)}-{stamp}-{commit[:7]}{'-dirty' if dirty else ''}"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.tar.xz"
    t = _Tar(path, name)
    skipped: dict[str, int] = {}
    for d in suite_dirs:
        for f in sorted(d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(d).as_posix()
            if (re.search(r"(^|/)blocks\.csv(\.gz)?$", rel) and not with_blocks) or \
               (re.search(r"(^|/)perf\.data(\.old)?$", rel) and not with_perf):
                skipped[rel.rsplit("/", 1)[-1]] = skipped.get(rel.rsplit("/", 1)[-1], 0) + 1
                continue
            t.add(f"results/{d.name}/{rel}", f.read_bytes())
    if with_source:
        # the work tree as it is (tracked + untracked, not ignored), so a dirty tree is still self-contained
        r = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                           capture_output=True, check=True)
        for rel in sorted(set(r.stdout.decode().split("\0")) - {""}):
            f = REPO / rel
            if rel.startswith("results/") or not f.is_file() or f.is_symlink():
                continue
            t.add(f"source/{rel}", f.read_bytes())
        if dirty:
            diff = subprocess.run(["git", "-C", str(REPO), "diff", "HEAD", "--binary", "--", ".", ":(exclude)results"],
                                  capture_output=True, check=False).stdout
            t.add("source/UNCOMMITTED.diff", diff)
    meta: dict[str, Any] = {
        "package": name,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "git": {"commit": commit, "describe": _git("describe", "--always", "--dirty"), "dirty": dirty},
        "suites": [{"name": d.name, "runs": _counts(d), "hosts": _hosts(d),
                    "has_inventory": (d / "hosts").is_dir()} for d in suite_dirs],
        "options": {"with_blocks": with_blocks, "with_perf": with_perf, "with_source": with_source},
        "left_out": skipped,
    }
    t.add("PACKAGE.json", (json.dumps(meta, indent=2) + "\n").encode())
    t.add("README.org", readme(name, meta).encode())
    t.sums.sort(key=lambda x: x[1])
    t.add("MANIFEST.sha256", "".join(f"{h}  {p}\n" for h, p in t.sums).encode(), manifest=False)
    t.close()
    meta["files"] = len(t.sums) + 1
    meta["bytes"] = path.stat().st_size
    return path, meta


def readme(name: str, meta: dict[str, Any]) -> str:
    suites = "\n".join(
        f"| ={s['name']}= | {', '.join(f'{k} {v}' for k, v in sorted(s['runs'].items()))} | "
        f"{', '.join(h['host'] + ' ' + (h['hashes'] or {}).get('all', '') for h in s['hosts']) or 'no inventory'} |"
        for s in meta["suites"])
    first = meta["suites"][0]["name"] if meta["suites"] else "<suite>"
    return f"""#+title: {name}

ct results, packaged {meta['created_at']} from commit ={meta['git']['describe']}=.

| Suite | Runs | Host inventory (hash) |
|-------+------+-----------------------|
{suites}

* Verify
#+begin_src sh
cd {name} && sha256sum -c --quiet MANIFEST.sha256
#+end_src

* Look
- =results/<suite>/runs.csv= (one row per run), =repeats.csv=, =runs.parquet=.
- =results/<suite>/hosts/<host>.json=: the machine (hostinv schema 1); =<host>.raw/=: command output behind it.
- =results/<suite>/r*/run.json=: one run, with the host snapshot before / after and drift flags.
#+begin_src sh
cd {name}/source && nix develop        # or any Python 3.12+ with polars, typer, rich, pydantic, pyyaml
ct show ../results/{first}
hostinv diff ../results/{first}/hosts/<a>.json <another inventory>.json
#+end_src

* Reproduce
#+begin_src sh
cd {name}/source && nix develop && just build
ct run testsuites/*_{first}.yaml      # file NNN_<writers>x<readers>_<suite>.yaml; then hostinv diff, ct show
#+end_src
{'- The work tree was dirty: =source/= is the work tree as run; =source/UNCOMMITTED.diff= shows what differs from the commit.' if meta['git']['dirty'] else ''}
Left out (local only): {', '.join(f'{k} x{v}' for k, v in meta['left_out'].items()) or 'nothing'}.
"""


def check_pack(path: Path) -> tuple[int, list[str]]:
    """(files checked, problems)."""
    problems: list[str] = []
    with tarfile.open(path) as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        man = next((n for n in members if n.endswith("/MANIFEST.sha256")), None)
        if not man:
            return 0, ["no MANIFEST.sha256"]
        prefix = man.rsplit("/", 1)[0]
        lines = tar.extractfile(members[man]).read().decode().splitlines()  # type: ignore[union-attr]
        listed = set()
        for ln in lines:
            h, rel = ln.split("  ", 1)
            listed.add(f"{prefix}/{rel}")
            m = members.get(f"{prefix}/{rel}")
            if m is None:
                problems.append(f"missing: {rel}")
                continue
            if hashlib.sha256(tar.extractfile(m).read()).hexdigest() != h:  # type: ignore[union-attr]
                problems.append(f"checksum differs: {rel}")
        for n in members:
            if n not in listed and n != man:
                problems.append(f"not in manifest: {n}")
    return len(lines), problems
