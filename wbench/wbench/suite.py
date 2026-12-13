"""Testsuite YAML: schema (pydantic), file:line errors, expansion into runs, run ids."""

from __future__ import annotations

import difflib
import hashlib
import itertools
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

# ---------------------------------------------------------------- methods

FILL_METHODS = [
    "byte_loop", "u64_loop", "u64_unroll8", "autovec", "memset",
    "avx2", "avx2_nt", "avx512", "avx512_nt", "rep_stosb", "pwrite",
]
COPY_METHODS = ["memcpy", "avx2_copy", "avx512_copy", "avx512_nt_copy", "rep_movsb", "pwrite"]
METHODS = list(dict.fromkeys(FILL_METHODS + COPY_METHODS))
NT_METHODS = {"avx2_nt", "avx512_nt", "avx512_nt_copy"}
NEEDS = {m: "avx512" for m in METHODS if m.startswith("avx512")} | {
    m: "avx2" for m in METHODS if m.startswith("avx2")
}
FD_METHODS = {"pwrite"}

Create = Literal["shm_open", "memfd", "sysv", "anon_shared", "hugetlbfs"]
Pages = Literal["4k", "thp", "2m", "1g"]
Prefault = Literal["none", "populate", "madvise", "touch", "mlock"]
PatternT = Literal["fill", "stage"]
Fence = Literal["per_message", "per_block", "end"]
PerfMode = Literal["off", "counters", "stat", "record", "strace"]
MethodT = Literal[tuple(METHODS)]  # type: ignore[valid-type]

# ---------------------------------------------------------------- sizes

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmg]?)(?:i?b)?\s*$", re.I)
_MUL = {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}


def parse_size(v: Any) -> int:
    """64 -> 64, '4k' -> 4096, '64k', '1g', '64m'."""
    if isinstance(v, bool):
        raise ValueError(f"not a size: {v!r}")
    if isinstance(v, int):
        return v
    m = _SIZE_RE.match(str(v))
    if not m:
        raise ValueError(f"not a size: {v!r} (use e.g. 64, 4k, 64k, 1g)")
    return int(float(m.group(1)) * _MUL[m.group(2).lower()])


def fmt_size(n: int) -> str:
    for suf, mul in (("g", 1 << 30), ("m", 1 << 20), ("k", 1 << 10)):
        if n >= mul and n % mul == 0:
            return f"{n // mul}{suf}"
    return str(n)


# ---------------------------------------------------------------- schema


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Params(_Strict):
    """One run's parameters (every key optional here; defaults fill in)."""

    method: MethodT | None = None
    msg_size: int | None = None
    region_size: int | None = None
    align: int | None = None
    create: Create | None = None
    pages: Pages | None = None
    prefault: Prefault | None = None
    pattern: PatternT | None = None
    fence: Fence | None = None
    warmup_passes: int | None = None
    passes: int | None = None
    repeats: int | None = None
    max_pass_s: float | None = None
    perf: PerfMode | None = None
    threads: int | None = None
    reader: Literal["none", "same_l3", "cross_l3"] | None = None

    @field_validator("msg_size", "region_size", "align", mode="before")
    @classmethod
    def _size(cls, v: Any) -> Any:
        return None if v is None else parse_size(v)


PARAM_KEYS = list(Params.model_fields)


class HostCfg(_Strict):
    cpu: Literal["auto"] | int = "auto"
    reserve_cpus: list[int] = []
    hugetlbfs_2m: str = "auto"
    hugetlbfs_1g: str = "auto"


class Group(_Strict):
    name: str
    description: str | None = None
    defaults: Params = Params()
    matrix: dict[str, list[Any]]

    @field_validator("matrix")
    @classmethod
    def _matrix_keys(cls, m: dict[str, list[Any]]) -> dict[str, list[Any]]:
        for k, vals in m.items():
            if k not in PARAM_KEYS:
                near = difflib.get_close_matches(k, PARAM_KEYS, n=1)
                raise ValueError(f"unknown matrix key {k!r}" + (f"; did you mean {near[0]!r}?" if near else ""))
            if not vals:
                raise ValueError(f"matrix key {k!r} has an empty list")
            for v in vals:  # validate each value as that parameter
                Params.model_validate({k: v})
        return m


class Suite(_Strict):
    name: str
    description: str | None = None
    host: HostCfg = HostCfg()
    defaults: Params = Params()
    sizes: Any = None  # anchor holder only
    groups: list[Group]


BUILTIN_DEFAULTS: dict[str, Any] = {
    "region_size": 1 << 30,
    "align": 64,
    "create": "shm_open",
    "pages": "4k",
    "prefault": "populate",
    "pattern": "fill",
    "fence": "per_block",
    "warmup_passes": 1,
    "passes": 5,
    "repeats": 3,
    "max_pass_s": 5.0,
    "perf": "counters",
    "threads": 1,
    "reader": "none",
}

# ---------------------------------------------------------------- errors with file:line


class SuiteError(Exception):
    """Schema errors, each as 'file:line: message'."""

    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def _line_map(text: str) -> dict[tuple, int]:
    """YAML path (tuple of keys / indices) -> 1-based line of that node."""
    out: dict[tuple, int] = {}

    def walk(node: yaml.Node, path: tuple) -> None:
        out[path] = node.start_mark.line + 1
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                key = k.value
                out[path + (key, "__key__")] = k.start_mark.line + 1
                walk(v, path + (key,))
        elif isinstance(node, yaml.SequenceNode):
            for i, v in enumerate(node.value):
                walk(v, path + (i,))

    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if root is not None:
        walk(root, ())
    return out


def _nearest_key(model: type[BaseModel], key: str) -> str | None:
    near = difflib.get_close_matches(key, list(model.model_fields), n=1)
    return near[0] if near else None


def _model_at(loc: tuple) -> type[BaseModel]:
    """Which model owns the last key of a pydantic error location."""
    if len(loc) >= 2 and loc[0] == "groups":
        if len(loc) >= 4 and loc[2] == "defaults":
            return Params
        return Group
    if loc and loc[0] == "defaults":
        return Params
    if loc and loc[0] == "host":
        return HostCfg
    return Suite


def _format_errors(path: str, text: str, err: ValidationError) -> list[str]:
    lines = _line_map(text)
    out = []
    for e in err.errors():
        loc = tuple(e["loc"])
        line = lines.get(loc + ("__key__",)) if loc else None
        if line is None:
            line = lines.get(loc)
        probe = loc
        while line is None and probe:
            probe = probe[:-1]
            line = lines.get(probe)
        where = ".".join(str(x) for x in loc)
        msg = e["msg"]
        if e["type"] == "extra_forbidden":
            near = _nearest_key(_model_at(loc[:-1]), str(loc[-1]))
            msg = f"unknown key {loc[-1]!r}" + (f"; did you mean {near!r}?" if near else "")
        out.append(f"{path}:{line or 1}: {where}: {msg}")
    return out


def load_suite(path: str | Path) -> tuple[Suite, str]:
    """Parses and validates a testsuite file. Raises SuiteError."""
    path = str(path)
    text = Path(path).read_text()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise SuiteError([f"{path}:{(mark.line + 1) if mark else 1}: YAML: {e}"]) from None
    if not isinstance(data, dict):
        raise SuiteError([f"{path}:1: top level must be a mapping"])
    try:
        return Suite.model_validate(data), text
    except ValidationError as e:
        raise SuiteError(_format_errors(path, text, e)) from None


# ---------------------------------------------------------------- expansion


@dataclass
class Run:
    id: str
    hash: str
    params: dict[str, Any]
    groups: list[str] = field(default_factory=list)


def normalize(params: dict[str, Any]) -> dict[str, Any]:
    """Drops keys that don't apply, so equal runs hash equal."""
    p = dict(params)
    m = p.get("method")
    # A method valid with only one pattern implies it (pattern matters only for pwrite).
    if m in FILL_METHODS and m not in COPY_METHODS:
        p["pattern"] = "fill"
    elif m in COPY_METHODS and m not in FILL_METHODS:
        p["pattern"] = "stage"
    if m not in NT_METHODS:
        p.pop("fence", None)
    return p


def params_hash(params: dict[str, Any]) -> str:
    canon = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()[:6]


def _merge(*layers: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for layer in layers:
        out.update({k: v for k, v in layer.items() if v is not None})
    return out


def expand(suite: Suite) -> list[Run]:
    """Built-in defaults < file defaults < group defaults < group matrix."""
    runs: dict[str, Run] = {}
    for g in suite.groups:
        base = _merge(BUILTIN_DEFAULTS, suite.defaults.model_dump(), g.defaults.model_dump())
        keys = list(g.matrix)
        for combo in itertools.product(*(g.matrix[k] for k in keys)):
            raw = dict(zip(keys, combo))
            vals = Params.model_validate(raw).model_dump()
            p = normalize(_merge(base, vals))
            missing = [k for k in ("method", "msg_size") if k not in p]
            if missing:
                raise SuiteError([f"group {g.name!r}: no value for {', '.join(missing)}"])
            h = params_hash(p)
            if h in runs:
                if g.name not in runs[h].groups:
                    runs[h].groups.append(g.name)
                continue
            runs[h] = Run(id="", hash=h, params=p, groups=[g.name])
    out = list(runs.values())
    for i, r in enumerate(out):
        r.id = f"r{i:04d}-{r.hash}"
    return out
