"""Every read of the machine goes through a Sources object.

Live (root "/"): files, globs, commands and process facts come from this machine.
Fixture (any other root): files come from the tree, command output from
<root>/cmd/<argv joined by _>.txt, process facts from <root>/facts.json.
Tests point at a fixture tree; no test touches the real machine.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any


def unavailable(reason: str) -> dict[str, str]:
    return {"unavailable": reason}


def is_unavailable(v: Any) -> bool:
    return isinstance(v, dict) and set(v) == {"unavailable"}


def cmd_name(argv: list[str]) -> str:
    """File name of a command's output: ethtool -k eth0 -> ethtool_-k_eth0.txt."""
    parts = [Path(argv[0]).name, *argv[1:]]
    return re.sub(r"[^A-Za-z0-9._+=,@%-]", "%", "_".join(parts))[:150] + ".txt"


class Sources:
    def __init__(self, root: str | Path = "/", sudo: bool | None = None, data_dir: Path | None = None) -> None:
        self.root = Path(root)
        self.live = self.root == Path("/")
        self.raw: dict[str, tuple[str, bool]] = {}  # name -> (text, has_ips)
        self._facts: dict[str, Any] | None = None
        if sudo is None:
            sudo = os.environ.get("HOSTINV_SUDO", "1") != "0"
        self.sudo = sudo and self.live
        if data_dir is None:
            if self.live:
                data_dir = Path(os.environ.get("HOSTINV_DATA", Path.home() / ".local/share/hostinv"))
            else:
                data_dir = self.root / "data"
        self.data_dir = data_dir
        self.recorder: Callable[[str, str, Any], None] | None = None  # capture-fixture hook

    # ---------------------------------------------------------------- files
    def path(self, p: str) -> Path:
        return self.root / p.lstrip("/")

    def read(self, p: str) -> str | None:
        try:
            txt = self.path(p).read_text(errors="replace").rstrip("\n")
        except (OSError, ValueError):
            return None
        if self.recorder:
            self.recorder("file", p, txt)
        return txt

    def read_bytes(self, p: str) -> bytes | None:
        try:
            b = self.path(p).read_bytes()
        except OSError:
            return None
        if self.recorder:
            self.recorder("bytes", p, b)
        return b

    def why(self, p: str) -> str:
        """Short reason a read failed."""
        fp = self.path(p)
        if not fp.exists():
            return f"missing: {p}"
        if not os.access(fp, os.R_OK):
            return f"permission denied: {p}"
        return f"unreadable: {p}"

    def get(self, p: str) -> Any:
        """File text, or {"unavailable": reason}."""
        v = self.read(p)
        return v if v is not None else unavailable(self.why(p))

    def get_int(self, p: str) -> Any:
        v = self.read(p)
        if v is None:
            return unavailable(self.why(p))
        try:
            return int(v.split()[0])
        except (ValueError, IndexError):
            return unavailable(f"not a number in {p}: {v[:40]!r}")

    def exists(self, p: str) -> bool:
        fp = self.path(p)
        ok = fp.exists() or fp.is_symlink() or (not self.live and Path(str(fp) + ".readlink").exists())
        if self.recorder:
            self.recorder("exists", p, ok)
        return ok

    def is_dir(self, p: str) -> bool:
        return self.path(p).is_dir()

    def readlink(self, p: str) -> str | None:
        try:
            t = os.readlink(self.path(p))
        except OSError:
            if self.live:
                return None
            f = Path(str(self.path(p)) + ".readlink")  # fixture: link target saved as text
            return f.read_text().strip() if f.exists() else None
        if self.recorder:
            self.recorder("link", p, t)
        return t

    def glob(self, pattern: str) -> list[str]:
        base = str(self.root).rstrip("/")
        out = []
        for m in self.root.glob(pattern.lstrip("/")):
            out.append("/" + str(m)[len(base):].lstrip("/"))
        return sorted(out, key=natural_key)

    def mtime(self, p: str) -> float | None:
        try:
            return self.path(p).stat().st_mtime
        except OSError:
            return None

    # ---------------------------------------------------------------- commands
    def which(self, name: str) -> bool:
        if self.live:
            return shutil.which(name) is not None or Path(name).is_absolute() and Path(name).exists()
        base = Path(name).name
        return any(f.name.startswith(base + "_") or f.name == base + ".txt" for f in (self.root / "cmd").glob("*"))

    def run(self, argv: list[str], timeout: float = 10, ok_codes: tuple[int, ...] = (0,), ips: bool = False,
            keep_raw: bool = True) -> tuple[str | None, str]:
        """(stdout, "") or (None, reason). stdout is kept for raw/ unless keep_raw=False."""
        name = cmd_name(argv)
        if self.live:
            if not self.which(argv[0]):
                return None, f"{argv[0]} not installed"
            try:
                r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                   env={**os.environ, "LC_ALL": "C"}, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return None, f"{argv[0]} timed out after {timeout:g} s"
            except OSError as e:
                return None, f"{argv[0]}: {e.strerror}"
            if r.returncode not in ok_codes:
                err = (r.stderr.strip().splitlines() or [""])[0][:160]
                reason = f"{Path(argv[0]).name} exit {r.returncode}: {err}".rstrip(": ")
                if self.recorder:
                    self.recorder("cmdfail", name, "exit " + reason.split(" exit ", 1)[1])
                return None, reason
            out = r.stdout
            if self.recorder:
                self.recorder("cmd", name, out)
        else:
            f = self.root / "cmd" / name
            if not f.exists():
                return None, f"{argv[0]} not installed"
            out = f.read_text()
            if out.startswith("#exit "):  # fixture of a failing command: "#exit 1: reason"
                return None, f"{Path(argv[0]).name} {out[1:].strip()}"
        if keep_raw:
            self.raw[name] = (out, ips)
        return out, ""

    # ---------------------------------------------------------------- process facts
    def fact(self, key: str, live: Callable[[], Any]) -> Any:
        """A fact about this process (hostname, rlimits, affinity, ...)."""
        if self.live:
            try:
                v = live()
            except Exception as e:  # noqa: BLE001
                v = unavailable(f"{type(e).__name__}: {e}")
            if self.recorder:
                self.recorder("fact", key, v)
            return v
        if self._facts is None:
            f = self.root / "facts.json"
            self._facts = json.loads(f.read_text()) if f.exists() else {}
        return self._facts.get(key, unavailable(f"fixture has no fact {key!r}"))


def natural_key(s: str) -> list[Any]:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def parse_cpulist(s: str) -> list[int]:
    out: list[int] = []
    for part in s.replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def parse_size(s: str) -> int | None:
    """'32K' / '1024 KB' / '32 MiB' -> bytes."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)(i?B?)\s*$", s.strip(), re.I)
    if not m:
        return None
    mul = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}[m.group(2).upper()]
    return int(float(m.group(1)) * mul)


def bracketed(s: Any) -> Any:
    """'always [madvise] never' -> 'madvise'."""
    if not isinstance(s, str):
        return s
    m = re.search(r"\[([^\]]+)\]", s)
    return m.group(1) if m else s.strip()


def kv_lines(text: str, sep: str = ":") -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if sep in line:
            k, v = line.split(sep, 1)
            out[k.strip()] = v.strip()
    return out
