"""Controller side of one `ring` run (plan 004 §4.1, §4.5, §14): place, drive the node
agent through PREPARE / READY / START / DONE / COLLECT / CLEANUP, merge the workers'
files into the run folder and compute the headline numbers.

  r0042-1a2b3c/
    run.json  status  timeseries.csv  hist_{e2e,transit,wait,lag}.csv  workers.json
    raw/<host>/   worker logs, commands, per-worker time series, per reader-stream histograms
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any

import hostinv

from . import hist
from . import host as hostmod
from . import placement as plc
from .agent import AgentClient, AgentError
from .kinds.ring import geometry, subscriptions
from .suite import Run

TS_PREFIX = "run_id,host,cpu,l3,medium,"

# perf: stat: where each line a worker pulls comes from (plan 004 §12)
FILL_EVENTS = {
    "AuthenticAMD": [
        "ls_any_fills_from_sys.local_l2",      # own L2
        "ls_any_fills_from_sys.local_ccx",     # L3 / another L2 in the same CCX (CCD)
        "ls_any_fills_from_sys.near_cache",    # another CCX's cache, same node
        "ls_any_fills_from_sys.far_cache",     # another node's cache
        "ls_any_fills_from_sys.dram_io_near",  # DRAM / IO, same node
        "ls_any_fills_from_sys.dram_io_far",
    ],
    "GenuineIntel": [
        "mem_load_retired.l1_hit", "mem_load_retired.l2_hit", "mem_load_retired.l3_hit",
        "mem_load_l3_hit_retired.xsnp_fwd", "mem_load_l3_hit_retired.xsnp_no_fwd",
        "mem_load_l3_miss_retired.local_dram", "mem_load_l3_miss_retired.remote_fwd",
    ],
}
_PERF_LIST: set[str] | None = None


def perf_events_available() -> set[str]:
    global _PERF_LIST
    if _PERF_LIST is None:
        import subprocess

        try:
            out = subprocess.run(["perf", "list", "--raw-dump"], capture_output=True, text=True, timeout=60, check=False).stdout
            _PERF_LIST = set(out.split())
        except (OSError, subprocess.TimeoutExpired):
            _PERF_LIST = set()
    return _PERF_LIST


def stat_events(host: dict[str, Any]) -> list[str]:
    ev = ["cycles", "instructions", "page-faults", "context-switches"]
    avail = perf_events_available()
    ev += [e for e in FILL_EVENTS.get(host.get("cpu", {}).get("vendor") or "", []) if e in avail]
    return ev


def perf_wrap(p: dict[str, Any], name: str, host: dict[str, Any]) -> list[str]:
    if p.get("perf") == "stat":
        return ["perf", "stat", "-x", ",", "-o", f"{{work}}/{name}.perf_stat.csv", "-e", ",".join(stat_events(host)), "--"]
    if p.get("perf") == "record":
        return ["perf", "record", "-g", "--user-callchains", "-q", "-o", f"{{work}}/{name}.perf.data", "--"]
    if p.get("perf") == "strace":  # which syscalls, how many (ptrace slows every syscall: not for latency)
        return ["strace", "-c", "-f", "-o", f"{{work}}/{name}.strace.txt", "--"]
    return []


def shm_dir(p: dict[str, Any], host: dict[str, Any], host_cfg: dict[str, Any]) -> str:
    pages = p.get("pages", "4k")
    if pages in ("2m", "1g"):
        d = hostmod.find_hugetlbfs("2M" if pages == "2m" else "1G", host_cfg.get(f"hugetlbfs_{pages}", "auto"))
        if not d:
            raise AgentError(f"no writable hugetlbfs mount for {pages}")
        return d
    return "/dev/shm"


def worker_specs(run: Run, pl: dict[str, Any], ring_dir: str, host: dict[str, Any]) -> tuple[list[dict], list[list[str]]]:
    """Worker specs for the agent and the start phases (writers first: they create the rings)."""
    p = run.params
    subs = subscriptions(p)
    readers_of = {w: [j for j in range(p["readers"]) if w in subs[j]] for w in range(p["writers"])}
    common: list[str] = ["--test", "ring"]
    skip = {"test", "writers", "readers", "placement", "subscribe", "cpus_writers", "cpus_readers", "cpus_driver",
            "repeat"}
    for k, v in p.items():
        if k in skip or v is None:
            continue
        if k == "perf":
            v = "counters" if v == "counters" else "off"
        common += [f"--{k}", str(v)]
    if p.get("perf") == "counters":
        ev = hostmod.events_arg(host.get("perf_events", {}))
        if ev:
            common += ["--events", ev]
    specs, writers, readers = [], [], []
    env = {}
    if p["medium"].startswith("aeron"):
        common += ["--aeron_dir", aeron_dir(run)]
        env = {"AERON_CLIENT_PRE_TOUCH_MAPPED_MEMORY": "true"}
    for i, cpu in enumerate(pl["writers"]):
        args = common + ["--role", "writer", "--id", str(i), "--readers", str(len(readers_of[i]))]
        if p["medium"] == "shm":
            args += ["--ring_path", f"{ring_dir}/ct-{run.id}-w{i}"]
        specs.append({"name": f"w{i}", "role": "writer", "cpu": cpu, "args": args, "env": env,
                      "wrap": perf_wrap(p, f"w{i}", host)})
        writers.append(f"w{i}")
    for j, cpu in enumerate(pl["readers"]):
        ws = subs[j]
        args = common + ["--role", "reader", "--id", str(j), "--streams", ",".join(map(str, ws))]
        if p["medium"] == "shm":
            args += ["--ring_paths", ",".join(f"{ring_dir}/ct-{run.id}-w{w}" for w in ws),
                     "--cursors", ",".join(str(readers_of[w].index(j)) for w in ws)]
        specs.append({"name": f"r{j}", "role": "reader", "cpu": cpu, "args": args, "env": env,
                      "wrap": perf_wrap(p, f"r{j}", host)})
        readers.append(f"r{j}")
    # shm / Aeron: writers create, readers attach. uws: writers are servers, readers connect.
    return specs, [writers, readers]


def aeron_dir(run: Run) -> str:
    return f"/dev/shm/ct-aeron-{run.id}"


def driver_spec(run: Run, pl: dict[str, Any]) -> dict[str, Any] | None:
    """The C media driver (aeronmd) for Aeron runs, pinned per placement; None for shm / uws.
    Env names checked against the linked aeronmd (plan 004 §11.1)."""
    p = run.params
    if not p["medium"].startswith("aeron"):
        return None
    mode = {"dedicated": "DEDICATED", "shared": "SHARED", "shared_network": "SHARED_NETWORK"}[p["threading"]]
    idle = p["idle"]
    env = {
        "AERON_DIR": aeron_dir(run),
        "AERON_DIR_DELETE_ON_START": "true",
        "AERON_DIR_DELETE_ON_SHUTDOWN": "true",
        "AERON_THREADING_MODE": mode,
        "AERON_TERM_BUFFER_SPARSE_FILE": "false",
        "AERON_TERM_BUFFER_LENGTH": p["term_length"],
        "AERON_IPC_TERM_BUFFER_LENGTH": p["term_length"],
        "AERON_MTU_LENGTH": p["mtu"],
        "AERON_IPC_MTU_LENGTH": p["mtu"],
        "AERON_SOCKET_SO_RCVBUF": p["socket_buf"],
        "AERON_SOCKET_SO_SNDBUF": p["socket_buf"],
    }
    if p.get("window"):
        env["AERON_PUBLICATION_TERM_WINDOW_LENGTH"] = p["window"]
        env["AERON_IPC_PUBLICATION_TERM_WINDOW_LENGTH"] = p["window"]
        env["AERON_RCV_INITIAL_WINDOW_LENGTH"] = p["window"]
    cpus = pl["driver"]
    if mode == "DEDICATED":
        env.update(AERON_CONDUCTOR_IDLE_STRATEGY=idle, AERON_SENDER_IDLE_STRATEGY=idle,
                   AERON_RECEIVER_IDLE_STRATEGY=idle)
        if len(cpus) >= 3:
            env.update(AERON_CONDUCTOR_CPU_AFFINITY=cpus[0], AERON_SENDER_CPU_AFFINITY=cpus[1],
                       AERON_RECEIVER_CPU_AFFINITY=cpus[2])
    elif mode == "SHARED":
        env["AERON_SHARED_IDLE_STRATEGY"] = idle
        if cpus:
            env["AERON_CONDUCTOR_CPU_AFFINITY"] = cpus[0]
    else:
        env.update(AERON_CONDUCTOR_IDLE_STRATEGY=idle, AERON_SHAREDNETWORK_IDLE_STRATEGY=idle)
        if len(cpus) >= 2:
            env.update(AERON_CONDUCTOR_CPU_AFFINITY=cpus[0], AERON_SENDER_CPU_AFFINITY=cpus[1])
    return {"cmd": ["aeronmd"], "env": {k: str(v) for k, v in env.items()}, "cpus": cpus, "dir": aeron_dir(run),
            "ready_timeout_s": 20}


def _ts_rows(path: Path, prefix: str) -> list[str]:
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    return [prefix + ln for ln in lines[1:] if ln]


def execute(run: Run, rdir: Path, host: dict[str, Any], host_cfg: dict[str, Any], client: AgentClient,
            timeout_s: float, rj: dict[str, Any], inv: Any = None) -> tuple[str, str | None]:
    """Runs one ring run through the agent; fills rj. Returns (status, reason)."""
    p = run.params
    topo = host.get("topology") or {}
    pl = plc.place_ring(p, topo, host_cfg)
    rj["placement"] = pl
    rj["geometry"] = geometry(p)
    ring_dir = shm_dir(p, host, host_cfg)
    specs, phases = worker_specs(run, pl, ring_dir, host)
    drv = driver_spec(run, pl)
    rj["driver"] = drv
    prefixes = [f"{ring_dir}/ct-{run.id}-", f"/dev/shm/ct-aeron-{run.id}"]
    raw = rdir / "raw" / host.get("hostname", "local")
    status, reason = "failed", None
    cpus = pl["writers"] + pl["readers"] + pl["driver"]
    try:
        rj["hostinv_agent"] = {"prepare": client.request("snapshot", run.id, cpus=cpus, timeout_s=30)["snapshot"]}
        t0 = time.monotonic()
        prep = client.request("prepare", run.id, workers=specs, phases=phases, driver=drv,
                              ready_timeout_s=60, timeout_s=180)
        rj["ready"] = prep["ready"]
        rj["prepare_s"] = time.monotonic() - t0
        start = client.request("start", run.id, delay_ms=300)
        rj["start_ns"] = start["start_ns"]
        res = client.request("wait", run.id, wait_s=timeout_s, timeout_s=timeout_s + 60)
        done = res["done"]
        rj["exit"] = res["exit"]
        if res.get("error"):
            reason = res["error"]
        bad = {n: d for n, d in done.items() if not d or d.get("status") != "ok"}
        if bad:
            n, d = next(iter(bad.items()))
            st = (d or {}).get("status", "failed")
            status = "skipped" if st == "skipped" and len(bad) == len(done) else "failed"
            reason = f"{n}: {(d or {}).get('reason') or reason or 'no DONE'}"
        else:
            status = "ok"
        col = client.request("collect", run.id, timeout_s=120)
        raw.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(col["tar_b64"])), mode="r:gz") as tar:
            tar.extractall(raw, filter="data")
        rj["workers"] = done
        rj["hostinv_agent"]["end"] = client.request("snapshot", run.id, cpus=cpus, timeout_s=30)["snapshot"]
    except AgentError as e:
        status, reason = "failed", str(e)
    finally:
        try:
            cl = client.request("cleanup", run.id, shm_prefixes=prefixes, timeout_s=60)
            rj["cleanup"] = {k: cl[k] for k in ("killed", "removed", "left")}
            if cl["left"] and status == "ok":
                status, reason = "failed", f"cleanup left: {', '.join(cl['left'])}"
        except AgentError as e:
            rj["cleanup"] = {"error": str(e)}
    snapshot_drift(inv, rj)
    if status == "ok":
        merge_results(run, rdir, raw, host, pl, rj)
    return status, reason


def merge_results(run: Run, rdir: Path, raw: Path, host: dict[str, Any], pl: dict[str, Any], rj: dict[str, Any]) -> None:
    """timeseries.csv, hist_*.csv, workers.json and the headline row (rj['core'])."""
    p = run.params
    done: dict[str, dict[str, Any]] = rj.get("workers", {})
    hostname = host.get("hostname", "local")
    topo = host.get("topology") or {}
    # time series: one file, long format
    header = None
    rows: list[str] = []
    for name in sorted(done):
        role, idx = name[0], int(name[1:])
        cpu = (pl["writers"] if role == "w" else pl["readers"])[idx]
        prefix = f"{run.id},{hostname},{cpu},{plc.group_of(topo, cpu)},{p['medium']},"
        f = raw / f"{name}.ts.csv"
        if f.exists() and header is None:
            header = TS_PREFIX + f.read_text().splitlines()[0]
        rows += _ts_rows(f, prefix)
    if header:
        (rdir / "timeseries.csv").write_text("\n".join([header] + rows) + "\n")
    # histograms: merge every reader-stream (e2e, transit) and every writer (wait, lag)
    hs = {
        "e2e": hist.merge(hist.read(f) for f in sorted(raw.glob("r*.s*.hist_e2e.csv"))),
        "transit": hist.merge(hist.read(f) for f in sorted(raw.glob("r*.s*.hist_transit.csv"))),
        "wait": hist.merge(hist.read(f) for f in sorted(raw.glob("w*.hist_wait.csv"))),
        "lag": hist.merge(hist.read(f) for f in sorted(raw.glob("w*.hist_lag.csv"))),
    }
    for k, h in hs.items():
        hist.write(h, rdir / f"hist_{k}.csv")
    (rdir / "workers.json").write_text(json.dumps(done, indent=1))
    row = headline(p, hs, done, pl, rj)
    if p.get("perf") == "stat":
        row.update(perf_stat_columns(raw, done, rj))
    elif p.get("perf") == "record":
        perf_reports(raw)
    elif p.get("perf") == "strace":
        row.update(strace_columns(raw, done, rj))
    rj["core"] = {"repeats": [row], "run": run_columns(p, pl, rj, done)}
    rj["tsc_hz"] = next((d.get("tsc_hz") for d in done.values() if d), None)
    rj["core"]["tsc_hz"] = rj["tsc_hz"]


def perf_stat_columns(raw: Path, done: dict[str, Any], rj: dict[str, Any]) -> dict[str, Any]:
    """Per message, per role, over the whole worker process (warmup included: perf stat
    can't see phases, and the 1 s TSC calibration is in it): <role>_stat_<event>_per_msg."""
    from .runner import parse_perf_stat

    out: dict[str, Any] = {}
    per_worker: dict[str, dict[str, float | None]] = {}
    totals: dict[str, dict[str, float]] = {"writer": {}, "reader": {}}
    msgs = {"writer": 0, "reader": 0}
    for name, d in done.items():
        st = parse_perf_stat(raw / f"{name}.perf_stat.csv")
        per_worker[name] = st
        role = "writer" if name.startswith("w") else "reader"
        if role == "writer":
            msgs[role] += (d or {}).get("tx_msgs", 0) + (d or {}).get("warmup_msgs", 0)
        else:
            msgs[role] += (d or {}).get("rx_msgs", 0) + sum(s.get("warmup_msgs", 0) for s in (d or {}).get("streams", []))
        for ev, v in st.items():
            if v is not None:
                totals[role][ev] = totals[role].get(ev, 0.0) + v
    rj["perf_stat"] = per_worker
    for role, evs in totals.items():
        for ev, v in evs.items():
            short = ev.split(".")[-1].replace("-", "_")
            out[f"{role}_stat_{short}_per_msg"] = v / msgs[role] if msgs[role] else None
    return out


def strace_columns(raw: Path, done: dict[str, Any], rj: dict[str, Any]) -> dict[str, Any]:
    """strace -c per worker (whole process): rj["strace"][worker] = {syscall: calls}; run row:
    <role>_strace_syscalls_per_msg and <role>_top_syscalls ("recvfrom:1.00,sendto:0.02")."""
    from .runner import parse_strace

    out: dict[str, Any] = {}
    per: dict[str, dict[str, int]] = {}
    for role, pre, key in (("writer", "w", "tx_msgs"), ("reader", "r", "rx_msgs")):
        tot: dict[str, int] = {}
        msgs = 0
        for name, d in done.items():
            if not name.startswith(pre):
                continue
            sc = parse_strace(raw / f"{name}.strace.txt")
            per[name] = sc
            for k, v in sc.items():
                tot[k] = tot.get(k, 0) + v
            msgs += (d or {}).get(key, 0)
        out[f"{role}_strace_syscalls_per_msg"] = tot.get("total", 0) / msgs if msgs else None
        top = sorted(((k, v) for k, v in tot.items() if k != "total"), key=lambda kv: -kv[1])[:5]
        out[f"{role}_top_syscalls"] = ",".join(f"{k}:{v / msgs:.2f}" for k, v in top) if msgs else ""
    rj["strace"] = per
    return out


def perf_reports(raw: Path) -> None:
    import subprocess

    for data in sorted(raw.glob("*.perf.data")):
        rep = subprocess.run(["perf", "report", "--stdio", "-i", str(data)], capture_output=True, text=True, timeout=600, check=False)
        data.with_suffix(".report.txt").write_text(rep.stdout)


def _exact_max(done: dict[str, Any], role: str, key: str) -> float | None:
    vals = [d.get(key, {}).get("max") for n, d in done.items() if n.startswith(role) and d and d.get(key)]
    vals = [v for v in vals if v is not None]
    return float(max(vals)) if vals else None


def headline(p: dict[str, Any], hs: dict[str, hist.Buckets], done: dict[str, Any], pl: dict[str, Any],
             rj: dict[str, Any]) -> dict[str, Any]:
    ws = {n: d for n, d in done.items() if n.startswith("w")}
    rs = {n: d for n, d in done.items() if n.startswith("r")}
    row: dict[str, Any] = {}
    row.update(hist.summary(hs["e2e"], "e2e", ["count", "mean", "p50", "p90", "p99", "p999", "p9999", "max"]))
    row.update(hist.summary(hs["transit"], "transit", ["mean", "p50", "p99", "p999", "max"]))
    row.update(hist.summary(hs["wait"], "wait", ["mean", "p50", "p99", "p999", "max"]))
    row.update(hist.summary(hs["lag"], "lag", ["mean", "p50", "p99", "max"]))
    for k, role in (("e2e", "r"), ("transit", "r"), ("wait", "w"), ("lag", "w")):
        m = _exact_max(done, role, k)
        if m is not None:
            row[f"{k}_max"] = m

    def rate(ds: dict[str, Any], n_key: str, ns_key: str = "measure_ns") -> float:
        return sum(d.get(n_key, 0) / d[ns_key] * 1e9 for d in ds.values() if d.get(ns_key))

    row["tx_msgs_per_s"] = rate(ws, "tx_msgs")
    row["tx_gb_per_s"] = rate(ws, "tx_bytes") / 1e9
    row["rx_msgs_per_s"] = rate(rs, "rx_msgs")
    row["rx_gb_per_s"] = rate(rs, "rx_bytes") / 1e9
    row["tx_msgs"] = sum(d.get("tx_msgs", 0) for d in ws.values())
    row["rx_msgs"] = sum(d.get("rx_msgs", 0) for d in rs.values())
    row["backpressure"] = sum(d.get("backpressure", 0) for d in ws.values())
    row["lost"] = sum(d.get("lost", 0) for d in rs.values())
    row["corrupt"] = sum(d.get("corrupt", 0) for d in rs.values())
    row["empty_polls"] = sum(d.get("empty_polls", 0) for d in rs.values())
    # identity: e2e = lag + wait + transit per delivery; checked on the means (every reader of a
    # stream sees every message once, so per-message writer means weigh the same as deliveries)
    if row.get("e2e_mean") is not None and None not in (row.get("lag_mean"), row.get("wait_mean"), row.get("transit_mean")):
        parts = row["lag_mean"] + row["wait_mean"] + row["transit_mean"]
        row["identity_err_ns"] = row["e2e_mean"] - parts
        row["identity_ok"] = abs(row["identity_err_ns"]) <= max(5.0, 0.02 * row["e2e_mean"])
    # per message hardware counters (meaningful at rate: max)
    for role, ds, n_key in (("writer", ws, "tx_msgs"), ("reader", rs, "rx_msgs")):
        msgs = sum(d.get(n_key, 0) for d in ds.values())
        for c, col in (("cycles", "cycles_per_msg"), ("instructions", "instructions_per_msg"),
                       ("llc_miss", "llc_miss_per_msg"), ("dtlb_miss", "dtlb_miss_per_msg"),
                       ("syscalls", "syscalls_per_msg")):
            vals = [(d.get("counters_measure") or {}).get(c) for d in ds.values()]
            row[f"{role}_{col}"] = sum(vals) / msgs if msgs and vals and None not in vals else None
        cyc, ins = row.get(f"{role}_cycles_per_msg"), row.get(f"{role}_instructions_per_msg")
        row[f"{role}_ipc"] = ins / cyc if cyc and ins else None
        for k in ("minflt", "majflt", "nvcsw", "nivcsw"):
            row[f"{role}_{k}"] = sum((d.get("rusage_measure") or {}).get(k, 0) for d in ds.values())
    flags = []
    if any(d.get("truncated") for d in ws.values()):
        flags.append("truncated")
    if any(d.get("reader_died") for d in ws.values()):
        flags.append("reader_died")
    if row["writer_minflt"] or row["reader_minflt"] or row["writer_majflt"] or row["reader_majflt"]:
        flags.append("faults")
    if row["writer_nivcsw"] or row["reader_nivcsw"]:
        flags.append("preempted")
    if row["writer_nvcsw"] or row["reader_nvcsw"]:
        flags.append("slept")
    if row["lost"]:
        flags.append("lost")
    if row["corrupt"]:
        flags.append("corrupt")
    if row.get("identity_ok") is False:
        flags.append("identity")
    drift = (rj.get("hostinv") or {}).get("drift") or []
    flags += drift
    row["flags"] = " ".join(flags)
    row["rate_note"] = "rate max: e2e ~ queueing (window / throughput)" if p.get("rate", "max") == "max" else None
    return row


def run_columns(p: dict[str, Any], pl: dict[str, Any], rj: dict[str, Any], done: dict[str, Any]) -> dict[str, Any]:
    g = dict(rj.get("geometry", {}))
    w0 = done.get("w0") or {}
    ring = w0.get("ring") or {}
    out = {k: g.get(k) for k in ("header_bytes", "payload_bytes", "framing_bytes", "slot_bytes", "frame_bytes",
                                 "lines_per_msg", "buffer_bytes", "window_bytes")}
    out.update({
        "writer_cpus": " ".join(map(str, pl["writers"])),
        "reader_cpus": " ".join(map(str, pl["readers"])),
        "driver_cpus": " ".join(map(str, pl["driver"])),
        "writer_l3": " ".join(map(str, pl["writer_l3"])),
        "reader_l3": " ".join(map(str, pl["reader_l3"])),
        "agent_cpu": pl.get("agent"),
        "stamp_overhead_ns": (w0.get("stamp_overhead_ns") or {}).get("median"),
        "huge_bytes": ring.get("huge_bytes"),
        "prefault_ns": ring.get("prefault_ns"),
    })
    return out


def snapshot_drift(inv: Any, rj: dict[str, Any]) -> None:
    """hostinv drift between the suite inventory, prepare and end (agent snapshots)."""
    snaps = rj.get("hostinv_agent") or {}
    if inv is None or "prepare" not in snaps:
        return
    before, after = snaps["prepare"], snaps.get("end", snaps["prepare"])
    flags = [f"{f}@prepare" for f in hostinv.drift(inv.state, before)]
    flags += [f"{f}@end" for f in hostinv.drift(before, after)]
    rj["hostinv"] = {"host": inv.host, "hashes": inv.hashes, "snapshots": {"prepare": before, "end": after},
                     "drift": flags}
    rj.pop("hostinv_agent", None)


def cleanup_dir(rdir: Path) -> None:
    if rdir.exists():
        shutil.rmtree(rdir)
