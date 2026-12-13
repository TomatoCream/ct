"""Hash groups: one hash per category, so a git commit does not look like a new machine.

Each section has a default category and rules [(path pattern, category)]; the first
rule whose pattern is a prefix of a leaf's path wins. "volatile" leaves are never hashed.
Patterns are dotted; "*" matches one key.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .model import CATEGORIES
from .sources import is_unavailable


def canonical(o: Any) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), default=str)


def h16(o: Any) -> str:
    return hashlib.sha256(canonical(o).encode()).hexdigest()[:16]


def _match(pattern: list[str], path: list[str]) -> bool:
    if len(pattern) > len(path):
        return False
    return all(p == "*" or p == k for p, k in zip(pattern, path, strict=False))


def classify(path: list[str], default: str, rules: list[list[str]]) -> str:
    for pat, cat in rules:
        if _match(pat.split("."), path):
            return cat
    return default


def leaves(o: Any, path: list[str] | None = None):
    """(path, value) for every leaf; lists and unavailable markers are leaves."""
    path = path or []
    if isinstance(o, dict) and o and not is_unavailable(o):
        for k, v in o.items():
            yield from leaves(v, [*path, str(k)])
    else:
        yield path, o


def _put(d: dict[str, Any], path: list[str], v: Any) -> None:
    for k in path[:-1]:
        d = d.setdefault(k, {})
    if path:
        d[path[-1]] = v


def split(sections: dict[str, Any], rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """category -> {section: {...leaves of that category...}}."""
    out: dict[str, dict[str, Any]] = {c: {} for c in (*CATEGORIES, "volatile")}
    for sec, body in sections.items():
        r = rules.get(sec, {"category": "software", "rules": []})
        for path, v in leaves(body):
            cat = classify(path, r["category"], r["rules"]) if path else r["category"]
            _put(out[cat].setdefault(sec, {}), path or ["value"], v)
    return out


def hashes(sections: dict[str, Any], rules: dict[str, Any]) -> dict[str, str]:
    parts = split(sections, rules)
    hs = {c: h16(parts[c]) for c in CATEGORIES}
    hs["all"] = h16([hs[c] for c in CATEGORIES])
    return hs
