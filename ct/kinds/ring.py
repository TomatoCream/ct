"""Test kind "ring": M writers x N readers over a medium (plan 004).

The main subject is our shared-memory ring (medium: shm); Aeron IPC / UDP and
WebSocket (uws) are comparison media. Runs go through the node agent
(ct agent): one ct-core worker process per writer and reader. C++: src/ring/.
Spec: plans/004_ring_latency.org.
"""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import field_validator

from .. import placement as plc
from .base import Kind, Strict, size_validator
from .c2c import PLACEMENTS

MEDIA = ("shm", "aeron_ipc", "aeron_udp", "uws")
HEADER = 32
SLOT_HEADER = 16

SHM_KEYS = {"ring_bytes", "commit", "batch", "policy", "framing", "slot_align", "cursor_every", "pad_lines", "pages",
            "max_readers", "dead_reader_ms"}
AERON_KEYS = {"threading", "idle", "term_length", "mtu", "socket_buf"}
UDP_KEYS = {"udp_port_base"}
UWS_KEYS = {"ws_batch", "ws_max_backpressure", "ws_port_base"}
EXPLICIT_KEYS = {"cpus_writers", "cpus_readers", "cpus_driver"}
# Always part of the run id, even at their default (plan 004 §13).
ID_KEYS = ("test", "medium", "writers", "readers")


class RingParams(Strict):
    medium: Literal[MEDIA] | None = None  # type: ignore[valid-type]
    writers: int | None = None
    readers: int | None = None
    repeat: int | None = None
    msg_size: int | None = None
    bytes: int | None = None
    warmup_bytes: int | None = None
    max_s: float | None = None
    interval_ms: int | None = None
    drain_timeout_ms: int | None = None
    rate: int | Literal["max"] | None = None
    placement: Literal[PLACEMENTS] | None = None  # type: ignore[valid-type]
    window: int | None = None
    cpus_writers: list[int] | None = None
    cpus_readers: list[int] | None = None
    cpus_driver: list[int] | None = None
    subscribe: Literal["all"] | dict[int, list[int]] | None = None
    read_mode: Literal["checksum", "copy"] | None = None
    fill: Literal["memset", "memcpy", "loop", "rep_stosb", "nt"] | None = None
    poll_limit: int | None = None
    # shm ring
    ring_bytes: int | None = None
    commit: Literal["slot", "batch"] | None = None
    batch: int | None = None
    policy: Literal["block", "overwrite"] | None = None
    framing: Literal["inline", "separate"] | None = None
    slot_align: int | None = None
    cursor_every: int | None = None
    pad_lines: int | None = None
    max_readers: int | None = None
    dead_reader_ms: int | None = None
    # aeron
    threading: Literal["dedicated", "shared", "shared_network"] | None = None
    idle: Literal["noop", "spin"] | None = None
    term_length: int | None = None
    mtu: int | None = None
    socket_buf: int | None = None
    udp_port_base: int | None = None
    # uws
    ws_batch: int | None = None
    ws_max_backpressure: int | None = None
    ws_port_base: int | None = None

    v_sizes = size_validator("msg_size", "bytes", "warmup_bytes", "window", "ring_bytes", "term_length", "mtu",
                             "socket_buf", "ws_max_backpressure", "slot_align")

    @field_validator("rate", mode="before")
    @classmethod
    def _rate(cls, v: Any) -> Any:
        if v is None or v == "max":
            return v
        from ..sizes import parse_size

        return parse_size(v)


DEFAULTS: dict[str, Any] = {
    "medium": "shm", "writers": 1, "readers": 1, "repeats": 1, "perf": "counters", "pages": "4k",
    "msg_size": 64, "bytes": 1 << 30, "warmup_bytes": 128 << 20, "max_s": 10.0, "interval_ms": 100,
    "drain_timeout_ms": 3000, "rate": "max", "placement": "same_l3", "subscribe": "all", "read_mode": "checksum",
    "fill": "memset", "poll_limit": 64,
    "ring_bytes": 128 << 20, "commit": "slot", "batch": 1, "policy": "block", "framing": "inline", "slot_align": 64,
    "cursor_every": 1, "pad_lines": 1, "max_readers": 64, "dead_reader_ms": 2000,
    "threading": "dedicated", "idle": "noop", "term_length": 32 << 20, "mtu": 1408, "socket_buf": 2 << 20,
    "udp_port_base": 40100,
    "ws_batch": 1, "ws_max_backpressure": 4 << 20, "ws_port_base": 41100,
}


def next_pow2(x: int) -> int:
    return 1 << max(0, (x - 1).bit_length())


def subscriptions(p: dict[str, Any]) -> dict[int, list[int]]:
    """reader -> writer ids it reads."""
    m, n = p["writers"], p["readers"]
    sub = p.get("subscribe", "all")
    if sub == "all" or sub is None:
        return {j: list(range(m)) for j in range(n)}
    return {j: sorted(int(w) for w in sub.get(j, sub.get(str(j), []))) for j in range(n)}


def geometry(p: dict[str, Any]) -> dict[str, Any]:
    """Derived sizes (mirror of shm_ring.hpp geometry() + the other media's buffers)."""
    msg = p["msg_size"]
    out: dict[str, Any] = {"msg_size": msg, "header_bytes": HEADER, "payload_bytes": max(0, msg - HEADER)}
    med = p["medium"]
    if med == "shm":
        fb = SLOT_HEADER if p["framing"] == "separate" else 0
        a = p["slot_align"]
        slot = -(-(fb + msg) // a) * a
        count = p["ring_bytes"] // slot
        win = min(max(p["window"] // slot, 1), count) if p.get("window") else count
        out.update(framing_bytes=fb, slot_bytes=slot, slot_count=count, lines_per_msg=slot / 64,
                   buffer_bytes=count * slot, window_bytes=win * slot, window_slots=win)
    elif med.startswith("aeron"):
        frame = -(-(32 + msg) // 32) * 32
        tl = p["term_length"]
        win = min(p["window"], tl // 2) if p.get("window") else tl // 2
        out.update(framing_bytes=32, frame_bytes=frame, lines_per_msg=frame / 64, buffer_bytes=3 * tl,
                   window_bytes=win)
    else:  # uws
        fb = 2 if msg <= 125 else 4 if msg <= 65535 else 10
        out.update(framing_bytes=fb, lines_per_msg=(msg + fb) / 64, buffer_bytes=p["ws_max_backpressure"],
                   window_bytes=p["ws_max_backpressure"])
    return out


def _thp_ok(host: dict[str, Any]) -> bool:
    shm = host.get("memory", {}).get("thp_shmem_enabled", "")
    return not (isinstance(shm, str) and re.search(r"\[(never|deny)\]", shm))


class Ring(Kind):
    name = "ring"
    about = "M writers x N readers over a shared-memory ring / Aeron / WebSocket"
    params = RingParams
    defaults = DEFAULTS
    metric = "e2e_p50"
    metric_label = "ns e2e p50"
    higher_is_better = False
    execution = "agent"
    repeat_as_runs = True
    table_cols = ("medium", "writers", "readers", "msg_size", "placement", "commit", "framing", "window",
                  "rx_msgs_per_s", "rx_gb_per_s", "e2e_p50", "e2e_p99", "transit_p50", "wait_p99", "lost", "corrupt",
                  "flags")

    def normalize(self, p):
        med = p.get("medium", "shm")
        drop: set[str] = set()
        if med != "shm":
            drop |= SHM_KEYS
        if not str(med).startswith("aeron"):
            drop |= AERON_KEYS
        if med != "aeron_udp":
            drop |= UDP_KEYS
        if med != "uws":
            drop |= UWS_KEYS
        if p.get("placement") != "explicit":
            drop |= EXPLICIT_KEYS
        if med == "shm":
            if p.get("commit") == "slot":
                drop.add("batch")
            else:
                drop.add("cursor_every")
        if p.get("window") and str(med).startswith("aeron"):
            p["term_length"] = max(64 << 10, next_pow2(2 * p["window"]))
            p["socket_buf"] = max(p.get("socket_buf") or 0, p["window"])
        if p.get("window") and med == "uws":
            p["ws_max_backpressure"] = p["window"]
        p.pop("repeats", None)  # expansion turned repeats into runs (repeat = 0..K-1)
        if not p.get("repeat"):
            p.pop("repeat", None)
        if p.get("subscribe") == "all":
            p.pop("subscribe", None)
        return {k: v for k, v in p.items() if k not in drop}

    def hash_params(self, p):
        """Only what differs from the built-in defaults, plus test / medium / writers / readers."""
        out = {k: v for k, v in p.items() if k in ID_KEYS or DEFAULTS.get(k, object()) != v}
        out.pop("repeats", None)
        return out

    def skip_reason(self, p, host, host_cfg):
        flags = host.get("cpu", {}).get("flags", {})
        if flags and not (flags.get("constant_tsc") and flags.get("nonstop_tsc")):
            return "CPU lacks constant_tsc + nonstop_tsc"
        med = p["medium"]
        media = host.get("build", {}).get("media", ["shm"])
        if med not in media:
            return f"medium {med} is not built into this ct-core (built: {', '.join(media)})"
        if p["writers"] < 1 or p["readers"] < 1:
            return "writers and readers must be >= 1"
        if p["msg_size"] < HEADER:
            return "msg_size must be >= 32 (the header)"
        if p.get("rate") not in ("max", None) and p["rate"] <= 0:
            return "rate must be > 0 or max"
        subs = subscriptions(p)
        if any(not ws for ws in subs.values()):
            return "subscribe: every reader needs at least one writer"
        if any(w >= p["writers"] or w < 0 for ws in subs.values() for w in ws):
            return "subscribe names a writer that does not exist"
        if med == "shm":
            if p["policy"] != "block":
                return "policy overwrite is not implemented yet"
            a = p["slot_align"]
            if a not in (16, 32, 64, 128, 256):
                return "slot_align must be 16, 32, 64, 128 or 256"
            if p["framing"] == "inline" and a < 32:
                return "framing inline needs slot_align >= 32"
            if p["fill"] == "nt" and a < 32:
                return "fill nt needs slot_align >= 32"
            if p["pad_lines"] not in (1, 2):
                return "pad_lines must be 1 or 2"
            g = geometry(p)
            if g["slot_count"] < 2:
                return "ring_bytes holds fewer than 2 slots"
            if p["commit"] == "batch" and not 1 <= p["batch"] <= g["slot_count"] // 2:
                return "batch must be 1..slot_count/2"
            if p["commit"] == "batch" and g["window_slots"] < p["batch"]:
                return "window holds fewer slots than one batch"
            readers_per_ring = max(sum(1 for ws in subs.values() if w in ws) for w in range(p["writers"]))
            if readers_per_ring > p["max_readers"]:
                return f"{readers_per_ring} readers on one ring > max_readers {p['max_readers']}"
            mem = host.get("memory", {})
            seg = p["ring_bytes"] + 8192
            if p["pages"] in ("2m", "1g"):
                page = (2 << 20) if p["pages"] == "2m" else (1 << 30)
                need = p["writers"] * -(-seg // page)
                hp = mem.get("hugepages", {}).get("2048kB" if p["pages"] == "2m" else "1048576kB", {})
                if hp.get("free", 0) < need:
                    return f"needs {need} free {p['pages']} huge pages, host has {hp.get('free', 0)}"
                mounts = [m for m in mem.get("hugetlbfs", []) if m.get("writable")
                          and m.get("pagesize", "").upper() == ("2M" if p["pages"] == "2m" else "1G")]
                if not mounts and host_cfg.get("hugetlbfs_" + p["pages"], "auto") == "auto":
                    return f"no writable hugetlbfs mount with pagesize={p['pages'].upper()}"
            if p["pages"] == "thp" and not _thp_ok(host):
                return "shmem THP disabled (shmem_enabled = never / deny)"
        if med.startswith("aeron"):
            tl = p["term_length"]
            if tl & (tl - 1) or not (64 << 10) <= tl <= (1 << 30):
                return "term_length must be a power of two in 64k..1g"
            if p["msg_size"] > min(16 << 20, tl // 8):
                return f"msg_size > Aeron max message length (term_length / 8 = {tl // 8})"
            if p["mtu"] % 32 or not 64 <= p["mtu"] <= 65504:
                return "mtu must be a multiple of 32 in 64..65504"
            if p.get("window") and p["window"] > p["socket_buf"]:
                return "window > socket_buf (aeronmd rejects a receiver window above SO_RCVBUF)"
        try:
            plc.place_ring(p, host.get("topology") or {}, host_cfg)
        except plc.NoFit as e:
            return str(e)
        return None

    def cpus(self, p, host, host_cfg):
        pl = plc.place_ring(p, host.get("topology") or {}, host_cfg)
        return pl["writers"] + pl["readers"] + pl["driver"]

    def _gbps(self, p: dict[str, Any]) -> float:
        msg = p["msg_size"]
        med = p["medium"]
        if med == "shm":
            per = 40e6 if p["placement"] in ("same_l3", "smt_sibling") else 20e6
            gbps = min(12.0, msg * per / 1e9)
        elif med.startswith("aeron"):
            gbps = min(6.0, msg * 15e6 / 1e9)
        else:
            gbps = min(2.0, msg * 300e3 * p.get("ws_batch", 1) / 1e9)
        if p.get("rate") not in (None, "max"):
            gbps = min(gbps, p["rate"] * msg / 1e9)
        return max(gbps, 1e-3)

    def estimate_s(self, p):
        gbps = self._gbps(p)
        warm = p["warmup_bytes"] / (gbps * 1e9)
        meas = min(p["max_s"], p["bytes"] / (gbps * 1e9))
        prefault = p.get("ring_bytes", 0) / 4e9
        return 2.5 + prefault + warm + meas

    def timeout_s(self, p):
        gbps = self._gbps(p)
        warm = p["warmup_bytes"] / (gbps * 1e9)
        return 60 + 3 * (warm + p["max_s"]) + p["drain_timeout_ms"] / 1000

    def repeat_rows(self, core):
        return list(core.get("repeats", []))

    def run_cols(self, core):
        return dict(core.get("run", {}))

    def describe(self, p):
        return {"what": f"{p.get('medium')} {p.get('writers')}x{p.get('readers')}", "size": p.get("msg_size"),
                "where": p.get("placement")}

    def live(self, agg):
        rx, p50, p99 = agg.get("rx_msgs_per_s"), agg.get("e2e_p50"), agg.get("e2e_p99")
        w99, lost = agg.get("wait_p99"), agg.get("lost")
        if not isinstance(rx, (int, float)):
            return "-", ""
        gb = agg.get("rx_gb_per_s")
        gbs = f" {gb:.2f} GB/s" if isinstance(gb, (int, float)) else ""
        first = f"{rx / 1e6:.2f} M msg/s{gbs}  e2e p50 {_ns(p50)} p99 {_ns(p99)}"
        second = f"wait p99 {_ns(w99)}" + (f"  lost {int(lost)}" if lost else "")
        return first, second


def _ns(v: Any) -> str:
    if not isinstance(v, (int, float)) or math.isnan(v):
        return "-"
    if v >= 1e6:
        return f"{v / 1e6:.2f} ms"
    if v >= 1e3:
        return f"{v / 1e3:.2f} us"
    return f"{v:.0f} ns"


KIND = Ring()
