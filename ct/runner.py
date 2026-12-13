"""Spawns ct-core per run: pinned, with timeouts, optionally under perf / strace."""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import agent as agentmod, disasm, host as hostmod, inventory, placement as plc, results, ring_run
from .plan import skip_reason, timeout_s
from .kinds import KINDS
from .kinds.write import NT_METHODS
from .suite import Run

REPO = Path(__file__).resolve().parents[1]


def core_binary() -> str:
    env = os.environ.get("CT_CORE")
    if env:
        return env
    local = REPO / "build" / "ct-core"
    if local.exists():
        return str(local)
    found = shutil.which("ct-core")
    if found:
        return found
    raise FileNotFoundError("ct-core not found: run `just build` or set CT_CORE")


def core_args(run: Run, rdir: Path, cpu: int, host: dict[str, Any], host_cfg: dict[str, Any], binary: str) -> list[str]:
    p = run.params
    args = [binary, "--run_id", run.id, "--out", str(rdir), "--cpu", str(cpu)]
    for k, v in p.items():
        if k == "perf":
            v = "counters" if v == "counters" else "off"
        if v is None:
            continue
        args += [f"--{k}", str(v)]
    if p["test"] == "write":
        for k in ("hugetlbfs_2m", "hugetlbfs_1g"):
            args += [f"--{k}", str(host_cfg.get(k, "auto"))]
    args += KINDS[p["test"]].core_extra_args(p, host, host_cfg)
    if p["perf"] == "counters":
        ev = hostmod.events_arg(host.get("perf_events", {}))
        if ev:
            args += ["--events", ev]
    return args


def tracepoints_ok() -> bool:
    try:
        r = subprocess.run(
            ["perf", "stat", "-e", "raw_syscalls:sys_enter", "--", "true"], capture_output=True, text=True, timeout=20
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def stat_events(host: dict[str, Any], method: str) -> list[str]:
    ev = ["cycles", "instructions", "page-faults"]
    for e in host.get("perf_events", {}).values():
        if isinstance(e, dict) and "name" in e:
            ev.append(e["name"])
    if host.get("tracepoints_ok"):
        ev += ["raw_syscalls:sys_enter", "syscalls:sys_enter_pwrite64"]
    return ev


def parse_perf_stat(path: Path) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split(",")
        if len(f) < 3:
            continue
        try:
            out[f[2]] = float(f[0])
        except ValueError:
            out[f[2]] = None  # <not supported> / <not counted>
    return out


def parse_strace(path: Path) -> dict[str, int]:
    """strace -c table -> {syscall: calls, 'total': calls}."""
    out: dict[str, int] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        f = line.split()
        if len(f) >= 5 and re.match(r"^\d+\.\d+$", f[0]):
            name = f[-1]
            nums = [x for x in f[1:-1] if re.match(r"^\d+(\.\d+)?$", x)]
            # columns: % time, seconds, usecs/call, calls, [errors]
            if len(nums) >= 3:
                out[name] = int(nums[2])
    return out


def last_json_line(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return None
    return None


def write_status(rdir: Path, status: str, reason: str | None) -> None:
    (rdir / "status").write_text(status if not reason or status == "ok" else f"{status}: {reason}\n")


def existing_status(suite_dir: Path, run: Run) -> tuple[Path | None, str | None]:
    for d in suite_dir.glob(f"r[0-9]*-{run.hash}"):
        st = d / "status"
        if st.exists():
            return d, st.read_text().split(":")[0].strip()
    return None, None


def execute(
    run: Run,
    suite_dir: Path,
    host: dict[str, Any],
    host_cfg: dict[str, Any],
    binary: str,
    disasm_res: dict[str, Any],
    inv: Any = None,
    client: agentmod.AgentClient | None = None,
) -> dict[str, Any]:
    rdir = suite_dir / run.id
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    cpu = host["writer"]["cpu"]
    p = run.params
    kind = KINDS[p["test"]]
    rj: dict[str, Any] = {
        "run_id": run.id,
        "groups": run.groups,
        "params": p,
        "cpu": cpu,
        "host_hash": host.get("hash"),
        "perf_mode": p["perf"],
        "headline_valid": p["perf"] in ("off", "counters"),
        "test": p["test"],
        "disasm": disasm_res.get(p["method"] if p["test"] == "write" else p["test"]) if p["test"] in ("write", "latency") else None,
        "glibc": {k: host.get("glibc", {}).get(k) for k in ("version", "x86_non_temporal_threshold", "x86_rep_stosb_threshold", "x86_rep_movsb_threshold", "GLIBC_TUNABLES")}
        if p.get("method") in ("memset", "memcpy")
        else None,
    }
    if p.get("method") in NT_METHODS:
        rj["note"] = "NT stores: lands in DRAM, not cache"

    reason = skip_reason(run, host, host_cfg)
    if reason:
        rj.update(status="skipped", reason=reason)
        (rdir / "run.json").write_text(json.dumps(rj, indent=1))
        write_status(rdir, "skipped", reason)
        return rj

    if kind.execution == "agent":
        return execute_agent(run, rdir, host, host_cfg, rj, inv, client)
    cpus = kind.cpus(p, host, host_cfg)
    rj["cpus"] = cpus
    args = core_args(run, rdir, cpu, host, host_cfg, binary)
    perf_dir = rdir / "perf"
    wrap: list[str] = []
    if p["perf"] == "stat":
        perf_dir.mkdir()
        wrap = ["perf", "stat", "-x", ",", "-o", str(perf_dir / "stat.csv"), "-e", ",".join(stat_events(host, p.get("method", ""))), "--"]
    elif p["perf"] == "record":
        perf_dir.mkdir()
        wrap = ["perf", "record", "-g", "--user-callchains", "-o", str(perf_dir / "perf.data"), "--"]
    elif p["perf"] == "strace":
        perf_dir.mkdir()
        wrap = ["strace", "-c", "-f", "-o", str(perf_dir / "strace.txt"), "--"]
    cmd = wrap + args
    rj["cmd"] = cmd

    before = inventory.snapshot(cpus)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s(run),
            preexec_fn=lambda: os.sched_setaffinity(0, set(cpus)),
        )
        stdout, stderr, rc = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
        rc = None
    rj["wall_s"] = time.monotonic() - t0
    if inv is not None:
        rj["hostinv"] = inventory.run_record(inv, before, inventory.snapshot(cpus))
    (rdir / "stderr.log").write_text(stderr)

    summary = last_json_line(stdout)
    if rc is None:
        status, reason = "failed", f"timeout after {timeout_s(run):.0f} s"
    elif summary is None:
        status, reason = "failed", f"exit {rc}, no JSON summary on stdout: {stderr[-300:]}"
    else:
        status = summary.get("status", "failed")
        reason = summary.get("reason")
        if rc == 2:
            status = "skipped"
        elif rc != 0 and status == "ok":
            status = "failed"
    rj["status"], rj["reason"] = status, reason
    if summary and summary.get("status") != "skipped" and "repeats" in summary:
        rj["core"] = summary

    blocks = rdir / "blocks.csv"
    if blocks.exists():
        (rdir / "blocks.csv.gz").write_bytes(gzip.compress(blocks.read_bytes(), 6))
        blocks.unlink()

    msgs_total = 0
    if rj.get("core"):
        msgs_total = sum(ps.get("msgs", 0) for r in rj["core"]["repeats"] for ps in r.get("passes", []))
    if p["perf"] == "stat":
        st = parse_perf_stat(perf_dir / "stat.csv")
        rj["perf_stat"] = st
        sys_n = st.get("raw_syscalls:sys_enter")
        rj["syscalls_per_msg_trace"] = sys_n / msgs_total if (sys_n is not None and msgs_total) else None
        rj["trace_source"] = "tracepoint" if sys_n is not None else {"unavailable": "tracepoints not allowed"}
    elif p["perf"] == "strace":
        sc = parse_strace(perf_dir / "strace.txt")
        rj["strace"] = sc
        tot = sc.get("total")
        rj["syscalls_per_msg_trace"] = tot / msgs_total if (tot is not None and msgs_total) else None
        rj["pwrite_per_msg_trace"] = sc.get("pwrite64", 0) / msgs_total if msgs_total else None
        rj["trace_source"] = "strace"
    elif p["perf"] == "record" and (perf_dir / "perf.data").exists():
        rep = subprocess.run(
            ["perf", "report", "--stdio", "-i", str(perf_dir / "perf.data")], capture_output=True, text=True, timeout=600
        )
        (perf_dir / "report.txt").write_text(rep.stdout)

    (rdir / "run.json").write_text(json.dumps(rj, indent=1))
    write_status(rdir, status, reason)
    return rj


def execute_agent(run: Run, rdir: Path, host: dict[str, Any], host_cfg: dict[str, Any], rj: dict[str, Any], inv: Any,
                  client: agentmod.AgentClient | None) -> dict[str, Any]:
    """A run whose workers the node agent spawns (kind ring)."""
    t0 = time.monotonic()
    if client is None:
        status, reason = "failed", "no node agent (ct agent) reachable"
    else:
        try:
            status, reason = ring_run.execute(run, rdir, host, host_cfg, client, timeout_s(run), rj, inv)
        except plc.NoFit as e:
            status, reason = "skipped", str(e)
        except (agentmod.AgentError, OSError) as e:
            status, reason = "failed", f"{type(e).__name__}: {e}"
    rj["wall_s"] = time.monotonic() - t0
    rj["status"], rj["reason"] = status, reason
    (rdir / "run.json").write_text(json.dumps(rj, indent=1, default=str))
    write_status(rdir, status, reason)
    return rj


def summary_line(rj: dict[str, Any]) -> dict[str, Any]:
    """Fields for the live table / run.log."""
    p = dict(rj["params"])
    p.setdefault("test", "write")
    kind = KINDS[p["test"]]
    out = {"id": rj["run_id"], "test": p["test"], **kind.describe(p), "status": rj["status"], "reason": rj.get("reason")}
    core = rj.get("core")
    agg = kind.aggregate(kind.repeat_rows(core)) if core and core.get("repeats") else {}
    out["result"], out["extra"] = kind.live(agg) if agg else ("-", "")
    out["metric"] = agg.get(kind.metric)
    return out


def run_suite(
    suite_path: Path,
    suite_text: str,
    suite_name: str,
    runs: list[Run],
    host_cfg: dict[str, Any],
    results_dir: Path,
    only: set[str] | None,
    force: bool,
    on_result: Callable[[dict[str, Any]], None],
    on_inventory: Callable[[Any, list[Any]], None] | None = None,
    no_spawn: bool = False,
) -> Path:
    binary = core_binary()
    suite_dir = results_dir / suite_name
    suite_dir.mkdir(parents=True, exist_ok=True)
    (suite_dir / "testsuite.yaml").write_text(suite_text)
    host = hostmod.collect(binary, host_cfg)
    host["tracepoints_ok"] = tracepoints_ok()
    (suite_dir / "host.json").write_text(json.dumps(host, indent=1, default=str))
    todo = [r for r in runs if not only or r.id in only or r.hash in only]
    inv, changes = inventory.suite_inventory(suite_dir, binary, todo, bool(host_cfg.get("self_test", True)),
                                             host["writer"]["cpu"])
    if on_inventory:
        on_inventory(inv, changes)
    dis = disasm.check(binary)
    (suite_dir / "disasm.json").write_text(json.dumps(dis, indent=1))
    log = (suite_dir / "run.log").open("a")
    client, spawned = None, None
    if any(KINDS[r.test].execution == "agent" for r in todo):
        client, spawned = connect_agent(host, host_cfg, suite_dir, no_spawn, log)
    log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} inventory {inv.host} {inv.hashes['all']} "
              f"checks: {', '.join(c.id for c in inv.checks if c.level != 'info') or 'ok'}"
              f"{'; changed since last run: ' + ', '.join(c.path for c in changes) if changes else ''}\n")
    for run in runs:
        if only and run.id not in only and run.hash not in only:
            continue
        old_dir, old_status = existing_status(suite_dir, run)
        if old_status == "ok" and not force:
            rj = json.loads((old_dir / "run.json").read_text())
            line = summary_line(rj)
            line["status"] = "ok (kept)"
            on_result(line)
            continue
        if old_dir and old_dir.name != run.id:
            shutil.rmtree(old_dir)
        rj = execute(run, suite_dir, host, host_cfg, binary, dis, inv, client)
        line = summary_line(rj)
        log.write(
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {run.id} {line['status']} {line['test']} {line['what']} {line['size']} "
            f"{line['where']} {line['result']} {line.get('reason') or ''}\n"
        )
        log.flush()
        on_result(line)
    if not only:
        # results/<suite> mirrors the suite file: drop runs the file no longer has
        keep = {r.hash for r in runs}
        for d in suite_dir.glob("r[0-9]*-*"):
            if d.is_dir() and d.name.rsplit("-", 1)[-1] not in keep:
                log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {d.name} removed: no longer in the suite\n")
                shutil.rmtree(d)
    if client is not None:
        if spawned is not None:
            try:
                client.request("shutdown", timeout_s=30)
            except (agentmod.AgentError, OSError):
                pass
            try:
                spawned.wait(timeout=30)
            except subprocess.TimeoutExpired:
                spawned.kill()
        client.close()
    log.close()
    results.write_tables(suite_dir)
    return suite_dir


def connect_agent(host: dict[str, Any], host_cfg: dict[str, Any], suite_dir: Path, no_spawn: bool, log: Any
                  ) -> tuple[agentmod.AgentClient | None, subprocess.Popen | None]:
    """Connects to the host's node agent; starts a local one when none listens (unless no_spawn)."""
    addr, port = host_cfg.get("addr", "127.0.0.1"), int(host_cfg.get("control_port", 7000))
    spawned = None
    if not agentmod.reachable(addr, port):
        if no_spawn or addr not in ("127.0.0.1", "localhost"):
            log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} no agent on {addr}:{port}\n")
            return None, None
        acpu = plc.agent_cpu(host.get("topology") or {}, host_cfg.get("agent_cpu", "auto"))
        spawned = agentmod.spawn_local(port, acpu, suite_dir / "agent.log")
    client = agentmod.AgentClient(addr, port)
    hello = client.request("hello", timeout_s=10)
    log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} agent {hello.get('host')} pid {hello.get('pid')} cpu {hello.get('cpu')}"
              f"{' (spawned)' if spawned else ''}\n")
    return client, spawned
