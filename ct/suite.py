"""Testsuite YAML: schema (pydantic), file:line errors, expansion into runs, run ids.

Every run has a `test` (a registered kind: write, latency, ...). The schema
accepts the keys of every kind; at expansion a run keeps only the keys of its
own kind, so one file's `defaults` can serve several kinds.
"""

from __future__ import annotations

import difflib
import hashlib
import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, create_model, field_validator

from .kinds import COMMON_DEFAULTS, KINDS, CommonParams
from .kinds.write import METHODS, NT_METHODS  # noqa: F401  (re-exported for callers)
from .sizes import fmt_size, parse_size  # noqa: F401

# ---------------------------------------------------------------- schema


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _union_params() -> type[BaseModel]:
    """One model with the keys of every kind (all optional)."""
    fields: dict[str, Any] = {}
    validators: dict[str, Any] = {}
    for model in [CommonParams] + [k.params for k in KINDS.values()]:
        for name, f in model.model_fields.items():
            fields.setdefault(name, (f.annotation, None))
        for vname, dec in model.__pydantic_decorators__.field_validators.items():
            validators[f"{model.__name__}_{vname}"] = field_validator(*dec.info.fields, mode=dec.info.mode)(dec.func)
    fields["test"] = (Literal[tuple(KINDS)] | None, None)  # type: ignore[valid-type]
    return create_model("Params", __base__=_Strict, __validators__=validators, **fields)


Params = _union_params()
PARAM_KEYS = list(Params.model_fields)


class HostCfg(_Strict):
    cpu: Literal["auto"] | int = "auto"
    reserve_cpus: list[int] = []
    # ring kind: node agent + placement (plan 004)
    addr: str = "127.0.0.1"
    control_port: int = 7000
    agent_cpu: Literal["auto"] | int = "auto"
    skip_first_core: bool = True
    hugetlbfs_2m: str = "auto"
    hugetlbfs_1g: str = "auto"
    self_test: bool = True  # hostinv probe at suite start (~5 s): TSC, read bandwidth, DRAM latency


class Group(_Strict):
    name: str
    description: str | None = None
    defaults: Params = Params()  # type: ignore[valid-type]
    matrix: dict[str, list[Any]]
    # sub-matrices applied only to runs with that value: when: {medium: {uws: {ws_batch: [1, 64]}}}
    when: dict[str, dict[str | int | float, dict[str, list[Any]]]] = {}

    @field_validator("when")
    @classmethod
    def _when_keys(cls, w: dict[str, dict[Any, dict[str, list[Any]]]]) -> dict[str, dict[Any, dict[str, list[Any]]]]:
        for key, by_value in w.items():
            if key not in PARAM_KEYS:
                near = difflib.get_close_matches(key, PARAM_KEYS, n=1)
                raise ValueError(f"unknown when key {key!r}" + (f"; did you mean {near[0]!r}?" if near else ""))
            for sub in by_value.values():
                Group._matrix_keys(sub)
        return w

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
    defaults: Params = Params()  # type: ignore[valid-type]
    sizes: Any = None  # anchor holder (YAML &anchor), not used directly
    vars: dict[str, Any] = {}  # more anchor holders: vars: {methods: &methods [...]}
    include: list[str] = []  # other suite files (relative to this one); their groups are appended
    groups: list[Group] = []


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


def _model_at(loc: tuple) -> type[BaseModel]:
    """Which model owns the last key of a pydantic error location."""
    if len(loc) >= 2 and loc[0] == "groups":
        if len(loc) >= 3 and loc[2] in ("defaults", "when"):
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
        probe = loc
        while line is None and probe:
            line = lines.get(probe)
            probe = probe[:-1]
        where = ".".join(str(x) for x in loc)
        msg = e["msg"]
        if e["type"] == "extra_forbidden":
            near = difflib.get_close_matches(str(loc[-1]), list(_model_at(loc[:-1]).model_fields), n=1)
            msg = f"unknown key {loc[-1]!r}" + (f"; did you mean {near[0]!r}?" if near else "")
        out.append(f"{path}:{line or 1}: {where}: {msg}")
    return out


def load_suite(path: str | Path, _seen: list[str] | None = None) -> tuple[Suite, str]:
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
    if data.get("include"):
        data = _with_includes(path, data, (_seen or []) + [str(Path(path).resolve())])
    if not data.get("groups"):
        raise SuiteError([f"{path}:1: no groups (and no include:)"])
    try:
        return Suite.model_validate(data), text
    except ValidationError as e:
        raise SuiteError(_format_errors(path, text, e)) from None


def _with_includes(path: str, data: dict[str, Any], seen: list[str]) -> dict[str, Any]:
    """include: [a.yaml, b.yaml] appends each file's groups, named "<suite>/<group>", with that
    file's defaults folded into each group's (this file's defaults < its defaults < the group's).
    The included files' host: sections are ignored: this file's applies. Nested includes work."""
    groups = list(data.get("groups") or [])
    for inc in data["include"]:
        ip = (Path(path).parent / inc).resolve()
        if str(ip) in seen:
            raise SuiteError([f"{path}:1: include cycle: {' -> '.join([*seen, str(ip)])}"])
        if not ip.exists():
            raise SuiteError([f"{path}:1: include {inc!r}: no such file ({ip})"])
        load_suite(ip, seen)  # its own errors, with its own file:line
        sub = yaml.safe_load(ip.read_text())
        if sub.get("include"):
            sub = _with_includes(str(ip), sub, [*seen, str(ip)])
        name = sub.get("name") or ip.stem
        for g in sub.get("groups") or []:
            g = dict(g)
            g["name"] = f"{name}/{g['name']}"
            g["defaults"] = {**(sub.get("defaults") or {}), **(g.get("defaults") or {})}
            groups.append(g)
    out = {k: v for k, v in data.items() if k != "include"}
    out["groups"] = groups
    return out


# ---------------------------------------------------------------- expansion


@dataclass
class Run:
    id: str
    hash: str
    params: dict[str, Any]
    groups: list[str] = field(default_factory=list)

    @property
    def test(self) -> str:
        return self.params["test"]


def params_hash(params: dict[str, Any]) -> str:
    canon = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()[:6]


def _merge(*layers: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for layer in layers:
        out.update({k: v for k, v in layer.items() if v is not None})
    return out


def resolve(user: dict[str, Any], where: str = "") -> dict[str, Any]:
    """User-given keys -> a run's full, normalized params for its kind."""
    test = user.get("test")
    if test is None:
        raise SuiteError([f"{where}no test: set `test:` ({' | '.join(KINDS)}) in defaults or the matrix"])
    kind = KINDS[test]
    p = _merge(COMMON_DEFAULTS, kind.defaults, user)
    p = {k: v for k, v in p.items() if k in kind.keys}  # keys of other kinds don't apply
    p = kind.normalize(p)
    missing = [k for k in kind.required if k not in p]
    if missing:
        raise SuiteError([f"{where}test {test!r} needs {', '.join(missing)}"])
    return p


def _product(m: dict[str, list[Any]]) -> list[dict[str, Any]]:
    keys = list(m)
    return [dict(zip(keys, combo)) for combo in itertools.product(*(m[k] for k in keys))]


def _same(a: Any, b: Any) -> bool:
    return a == b or str(a) == str(b)


def _with_when(g: Group, p: dict[str, Any], where: str) -> list[dict[str, Any]]:
    """Expands one matrix combination by every `when:` sub-matrix whose value it has
    (compared with the resolved value, so a kind's default matches too)."""
    out = [p]
    if not g.when:
        return out
    full = resolve(dict(p), where)
    for key, by_value in g.when.items():
        for value, sub in by_value.items():
            if key in full and _same(full[key], Params.model_validate({key: value}).model_dump()[key]):
                subs = [Params.model_validate(s).model_dump(exclude_none=True) for s in _product(sub)]
                out = [_merge(q, s) for q in out for s in subs]
    return out


def expand(suite: Suite) -> list[Run]:
    """Built-in defaults < file defaults < group defaults < group matrix < group `when:` sub-matrices."""
    runs: dict[str, Run] = {}
    for g in suite.groups:
        base = _merge(suite.defaults.model_dump(), g.defaults.model_dump())
        for combo in _product(g.matrix):
            vals = Params.model_validate(combo).model_dump()
            merged = _merge(base, vals)
            test = merged.get("test")
            kind = KINDS.get(test) if test else None
            reps = [None]
            if kind is not None and kind.repeat_as_runs:
                k = merged.get("repeats") or kind.defaults.get("repeats", 1)
                reps = list(range(int(k)))
            for user in _with_when(g, merged, f"group {g.name!r}: "):
                for r in reps:
                    u = dict(user, repeat=r) if r else dict(user)
                    p = resolve(u, f"group {g.name!r}: ")
                    h = params_hash(KINDS[p["test"]].hash_params(p))
                    if h in runs:
                        if g.name not in runs[h].groups:
                            runs[h].groups.append(g.name)
                        continue
                    runs[h] = Run(id="", hash=h, params=p, groups=[g.name])
    out = list(runs.values())
    for i, r in enumerate(out):
        r.id = f"r{i:04d}-{r.hash}"
    return out
