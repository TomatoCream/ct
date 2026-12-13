"""Schema v1 models. Facts are plain JSON values or {"unavailable": "<reason>"}; never None."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA = 1
CATEGORIES = ("hardware", "platform", "software", "settings")
Severity = Literal["breaking", "major", "minor", "info"]


class Unavailable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unavailable: str


class Check(BaseModel):
    id: str
    level: Literal["info", "warn", "error"]
    message: str
    fix: str = ""


class DiffEntry(BaseModel):
    path: str
    a: Any = None
    b: Any = None
    severity: Severity
    category: str = ""


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="allow")
    time: str
    loadavg: Any
    uptime_s: Any
    governor: Any
    boost: Any
    epp: Any
    thp: Any
    smt_control: Any
    on_ac: Any
    platform_profile: Any
    cpu_khz: dict[str, Any] = Field(default_factory=dict)
    temps_c: dict[str, float] = Field(default_factory=dict)
    throttle: Any = None
    hugepages_free: dict[str, Any] = Field(default_factory=dict)
    busy_procs: list[dict[str, Any]] = Field(default_factory=list)


class Inventory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: int = Field(SCHEMA, alias="schema")
    host: str
    collected_at: str
    hostinv_version: str
    hashes: dict[str, str]
    sections: dict[str, Any]
    state: dict[str, Any] = Field(default_factory=dict)
    self_test: dict[str, Any] = Field(default_factory=dict)
    checks: list[Check] = Field(default_factory=list)
    # how each section is split into hash categories (kept so diff works on saved files)
    rules: dict[str, Any] = Field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")
