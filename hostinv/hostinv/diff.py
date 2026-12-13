"""Diff of two inventories, each difference graded by how much it matters."""

from __future__ import annotations

from typing import Any

from .hashing import classify, leaves
from .model import CATEGORIES, DiffEntry

ORDER = {"breaking": 0, "major": 1, "minor": 2, "info": 3}
MAJOR_PLATFORM = ("cpu.microcode", "os.kernel_release", "os.kernel_build", "security.")
ABSENT = "<absent>"


def _d(inv: Any) -> dict[str, Any]:
    return inv.to_json() if hasattr(inv, "to_json") else inv


def _norm(path: str, v: Any) -> Any:
    """Lists whose order means nothing are compared as sets (not topology)."""
    if isinstance(v, list) and not path.startswith("topology.") and all(not isinstance(x, (dict, list)) for x in v):
        return sorted(v, key=str)
    return v


def _flat(sections: dict[str, Any]) -> dict[str, tuple[str, list[str], Any]]:
    out = {}
    for sec, body in sections.items():
        for path, v in leaves(body):
            key = ".".join([sec, *path])
            out[key] = (sec, path, v)
    return out


def diff(a: Any, b: Any, all: bool = False) -> list[DiffEntry]:  # noqa: A002
    a, b = _d(a), _d(b)
    rules = {**b.get("rules", {}), **a.get("rules", {})}
    fa, fb = _flat(a.get("sections", {})), _flat(b.get("sections", {}))
    out: list[DiffEntry] = []
    for key in sorted(set(fa) | set(fb)):
        sec, path, va = fa.get(key, (None, None, ABSENT))
        sec2, path2, vb = fb.get(key, (None, None, ABSENT))
        sec, path = sec or sec2, path if path is not None else path2
        if _norm(key, va) == _norm(key, vb):
            continue
        r = rules.get(sec, {"category": "software", "rules": []})
        cat = classify(path, r["category"], r["rules"]) if path else r["category"]
        if cat == "volatile":
            sev = "info"
        elif cat == "hardware":
            sev = "breaking"
        elif cat == "settings":
            sev = "major"
        elif cat == "platform":
            sev = "major" if key.startswith(MAJOR_PLATFORM) else "minor"
        else:
            sev = "minor"
        out.append(DiffEntry(path=key, a=va, b=vb, severity=sev, category=cat))
    sa, sb = a.get("self_test", {}), b.get("self_test", {})
    for k in sorted(set(sa) | set(sb)):
        va, vb = sa.get(k, ABSENT), sb.get(k, ABSENT)
        if va == vb:
            continue
        sev = "info"
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and k != "cpu" and va:
            if abs(vb - va) / abs(va) > 0.10:
                sev = "major"
        out.append(DiffEntry(path=f"self_test.{k}", a=va, b=vb, severity=sev, category="volatile"))
    if not all:
        out = [e for e in out if e.severity != "info"]
    out.sort(key=lambda e: (ORDER[e.severity], e.path))
    return out


def exit_code(entries: list[DiffEntry]) -> int:
    """0 same / 1 minor / 2 major / 3 breaking (info does not count)."""
    sev = {e.severity for e in entries}
    return 3 if "breaking" in sev else 2 if "major" in sev else 1 if "minor" in sev else 0


def compatible(a: Any, b: Any, allow: set[str] | frozenset[str] = frozenset({"software"})) -> bool:
    ha, hb = _d(a)["hashes"], _d(b)["hashes"]
    return all(ha.get(c) == hb.get(c) for c in CATEGORIES if c not in allow)
