"""Node agent (plan 004 §4.2-4.4): spawns, pins and collects ring workers on one host.

Control protocol: JSON lines over TCP (TCP_NODELAY), one reply per request, every
request and reply carries run_id. Requests:

  hello                                   -> host, pid, cpu, binary
  prepare   run_id, workers, phases, ready_timeout_s, driver?
                                          -> spawn each phase's workers, wait for READY
  start     run_id, delay_ms              -> START <realtime_ns> to every worker
  wait      run_id, wait_s                -> DONE summaries (or the reason they are missing)
  collect   run_id                        -> tar.gz (base64) of the run's work dir
  cleanup   run_id, shm_prefixes          -> kill leftovers, stop driver, delete shm, verify
  snapshot  run_id, cpus                  -> hostinv state snapshot
  shutdown

Workers: ct-core --test ring ... (this agent's own binary), stdout = READY / DONE lines.
"""

from __future__ import annotations

import base64
import io
import json
import os
import selectors
import shutil
import signal
import socket
import subprocess
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROTOCOL = 1


@dataclass
class Worker:
    name: str
    role: str
    cpu: int
    proc: subprocess.Popen
    ready: dict[str, Any] | None = None
    done: dict[str, Any] | None = None
    buf: str = ""
    stderr_path: Path | None = None


@dataclass
class RunState:
    run_id: str
    work: Path
    workers: list[Worker] = field(default_factory=list)
    driver: subprocess.Popen | None = None
    driver_dir: str | None = None


class AgentError(Exception):
    pass


def _consume(w: Worker, want: str) -> bool:
    """Parses complete lines in w.buf; True once the worker has its `want` line."""
    while "\n" in w.buf:
        line, w.buf = w.buf.split("\n", 1)
        line = line.strip()
        if line.startswith("READY "):
            w.ready = json.loads(line[6:])
        elif line.startswith("DONE "):
            w.done = json.loads(line[5:])
            if want == "READY" and w.ready is None:
                raise AgentError(f"{w.name}: {w.done.get('status')}: {w.done.get('reason')}")
        if (w.ready if want == "READY" else w.done) is not None:
            return True
    return False


def _read_lines(workers: list[Worker], want: str, timeout_s: float) -> None:
    """Reads stdout of every worker until each has a `want` line (READY / DONE). Raises AgentError."""
    sel = selectors.DefaultSelector()
    pending: dict[str, Worker] = {}
    for w in workers:
        if (w.ready if want == "READY" else w.done) is None and not _consume(w, want):
            pending[w.name] = w
            sel.register(w.proc.stdout.fileno(), selectors.EVENT_READ, w)
    deadline = time.monotonic() + timeout_s
    try:
        while pending:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AgentError(f"timeout after {timeout_s:.0f} s waiting for {want} from {', '.join(sorted(pending))}")
            for key, _ in sel.select(min(left, 0.5)):
                w: Worker = key.data
                if w.name not in pending:
                    continue
                raw = os.read(w.proc.stdout.fileno(), 65536)
                if not raw:  # EOF
                    sel.unregister(w.proc.stdout.fileno())
                    pending.pop(w.name, None)
                    rc = w.proc.wait(timeout=5)
                    if want == "READY" and w.ready is None:
                        msg = _parse_done(w.buf)
                        raise AgentError(f"{w.name} exited ({rc}) before READY: "
                                         f"{(msg or {}).get('reason') or w.buf[-300:] or _tail(w)}")
                    if want == "DONE" and w.done is None:
                        w.done = _parse_done(w.buf) or {"status": "failed", "reason": f"exit {rc}, no DONE: {_tail(w)}"}
                    continue
                w.buf += raw.decode(errors="replace")
                if _consume(w, want):
                    pending.pop(w.name)
                    sel.unregister(w.proc.stdout.fileno())
    finally:
        sel.close()


def _parse_done(buf: str) -> dict[str, Any] | None:
    for line in reversed(buf.splitlines()):
        if line.startswith("DONE "):
            try:
                return json.loads(line[5:])
            except json.JSONDecodeError:
                return None
    return None


def _tail(w: Worker) -> str:
    """Last lines of the worker's stderr log."""
    try:
        return w.stderr_path.read_text()[-300:]
    except (AttributeError, OSError):
        return ""


class Agent:
    def __init__(self, port: int = 7000, cpu: int | None = None, bind: str = "127.0.0.1",
                 work_dir: str | Path | None = None, binary: str | None = None):
        self.port = port
        self.cpu = cpu
        self.bind = bind
        self.work_dir = Path(work_dir or f"/tmp/ct-agent-{os.getuid()}")
        self.binary = binary
        self.runs: dict[str, RunState] = {}
        self.stop = False

    # ------------------------------------------------------------ server

    def serve(self) -> None:
        if self.cpu is not None:
            os.sched_setaffinity(0, {self.cpu})
        if self.binary is None:
            from .runner import core_binary

            self.binary = core_binary()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.bind, self.port))
        srv.listen(4)
        while not self.stop:
            conn, _ = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with conn, conn.makefile("rw", encoding="utf-8", newline="\n") as f:
                for line in f:
                    if not line.strip():
                        continue
                    reply = self.handle(line)
                    f.write(json.dumps(reply) + "\n")
                    f.flush()
                    if self.stop:
                        break
        for rid in list(self.runs):
            self._cleanup(rid, [])
        srv.close()

    def handle(self, line: str) -> dict[str, Any]:
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            return {"ok": False, "error": f"bad JSON: {e}", "run_id": None}
        op, rid = req.get("op"), req.get("run_id")
        try:
            fn = getattr(self, f"op_{op}", None)
            if fn is None:
                raise AgentError(f"unknown op {op!r}")
            out = fn(req) or {}
            return {"ok": True, "op": op, "run_id": rid, **out}
        except Exception as e:  # noqa: BLE001  every request gets exactly one reply
            return {"ok": False, "op": op, "run_id": rid, "error": f"{type(e).__name__}: {e}"}

    # ------------------------------------------------------------ ops

    def op_hello(self, req: dict[str, Any]) -> dict[str, Any]:
        return {"protocol": PROTOCOL, "host": socket.gethostname(), "pid": os.getpid(), "cpu": self.cpu,
                "binary": self.binary, "work_dir": str(self.work_dir)}

    def op_shutdown(self, req: dict[str, Any]) -> dict[str, Any]:
        self.stop = True
        return {}

    def op_snapshot(self, req: dict[str, Any]) -> dict[str, Any]:
        import hostinv

        return {"snapshot": hostinv.snapshot(cpus=list(req.get("cpus", [])))}

    def op_prepare(self, req: dict[str, Any]) -> dict[str, Any]:
        rid = req["run_id"]
        if rid in self.runs:
            self._cleanup(rid, [])
        work = self.work_dir / rid
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        st = RunState(rid, work)
        self.runs[rid] = st
        drv = req.get("driver")
        if drv:
            self._start_driver(st, drv)
        timeout = float(req.get("ready_timeout_s", 30))
        by_name = {w["name"]: w for w in req["workers"]}
        for phase in req.get("phases") or [[w["name"] for w in req["workers"]]]:
            started = []
            for name in phase:
                spec = by_name[name]
                started.append(self._spawn(st, spec))
            _read_lines(started, "READY", timeout)
        return {"ready": {w.name: w.ready for w in st.workers}, "work_dir": str(work)}

    def op_start(self, req: dict[str, Any]) -> dict[str, Any]:
        st = self._run(req)
        t = time.time_ns() + int(req.get("delay_ms", 300)) * 1_000_000
        for w in st.workers:
            w.proc.stdin.write(f"START {t}\n")
            w.proc.stdin.flush()
        return {"start_ns": t}

    def op_wait(self, req: dict[str, Any]) -> dict[str, Any]:
        st = self._run(req)
        timeout = float(req.get("wait_s", 600))
        err = None
        try:
            _read_lines(st.workers, "DONE", timeout)
        except AgentError as e:
            err = str(e)
        for w in st.workers:
            try:
                w.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        return {"done": {w.name: w.done for w in st.workers},
                "exit": {w.name: w.proc.returncode for w in st.workers}, "error": err}

    def op_collect(self, req: dict[str, Any]) -> dict[str, Any]:
        st = self._run(req)
        bio = io.BytesIO()
        with tarfile.open(fileobj=bio, mode="w:gz") as tar:
            tar.add(st.work, arcname=".")
        return {"tar_b64": base64.b64encode(bio.getvalue()).decode()}

    def op_cleanup(self, req: dict[str, Any]) -> dict[str, Any]:
        return self._cleanup(req["run_id"], req.get("shm_prefixes", []))

    # ------------------------------------------------------------ internals

    def _run(self, req: dict[str, Any]) -> RunState:
        rid = req.get("run_id")
        if rid not in self.runs:
            raise AgentError(f"no prepared run {rid!r}")
        return self.runs[rid]

    def _spawn(self, st: RunState, spec: dict[str, Any]) -> Worker:
        cpu = int(spec["cpu"])
        args = [self.binary, *[str(a) for a in spec["args"]], "--out", str(st.work), "--cpu", str(cpu),
                "--run_id", st.run_id]
        wrap = [str(a).replace("{work}", str(st.work)) for a in spec.get("wrap", [])]
        err = (st.work / f"{spec['name']}.stderr.log").open("w")
        env = dict(os.environ, **{k: str(v) for k, v in (spec.get("env") or {}).items()})
        proc = subprocess.Popen(wrap + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, text=True,
                                bufsize=1, env=env, preexec_fn=lambda: os.sched_setaffinity(0, {cpu}),
                                start_new_session=True)
        w = Worker(spec["name"], spec.get("role", ""), cpu, proc)
        w.stderr_path = st.work / f"{spec['name']}.stderr.log"
        (st.work / f"{spec['name']}.cmd").write_text(" ".join(wrap + args) + "\n")
        st.workers.append(w)
        return w

    def _start_driver(self, st: RunState, drv: dict[str, Any]) -> None:
        cpus = [int(c) for c in drv.get("cpus", [])]
        env = dict(os.environ, **{k: str(v) for k, v in drv.get("env", {}).items()})
        log = (st.work / "driver.log").open("w")
        cmd = drv["cmd"]
        exe = shutil.which(cmd[0])
        if not exe:
            raise AgentError(f"{cmd[0]} not found on PATH")
        st.driver = subprocess.Popen([exe, *cmd[1:]], stdout=log, stderr=subprocess.STDOUT, env=env,
                                     preexec_fn=(lambda: os.sched_setaffinity(0, set(cpus))) if cpus else None,
                                     start_new_session=True)
        st.driver_dir = drv.get("dir")
        (st.work / "driver.cmd").write_text(" ".join([exe, *cmd[1:]]) + "\n" +
                                            "\n".join(f"{k}={v}" for k, v in sorted(drv.get("env", {}).items())) + "\n")
        # ready when the driver's CnC file exists
        cnc = Path(drv["dir"]) / "cnc.dat" if drv.get("dir") else None
        deadline = time.monotonic() + float(drv.get("ready_timeout_s", 10))
        while cnc is not None and not cnc.exists():
            if st.driver.poll() is not None:
                raise AgentError(f"driver exited ({st.driver.returncode}): {(st.work / 'driver.log').read_text()[-400:]}")
            if time.monotonic() > deadline:
                raise AgentError("driver not ready (no cnc.dat)")
            time.sleep(0.02)

    def _cleanup(self, rid: str, shm_prefixes: list[str]) -> dict[str, Any]:
        st = self.runs.pop(rid, None)
        killed: list[str] = []
        if st:
            for w in st.workers:
                if w.proc.poll() is None:
                    try:
                        os.killpg(w.proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    w.proc.wait(timeout=5)
                    killed.append(w.name)
                for s in (w.proc.stdin, w.proc.stdout):
                    if s is not None and not s.closed:
                        s.close()
            if st.driver and st.driver.poll() is None:
                st.driver.terminate()
                try:
                    st.driver.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(st.driver.pid, signal.SIGKILL)
                    st.driver.wait(timeout=5)
            if st.driver_dir and Path(st.driver_dir).exists():
                shutil.rmtree(st.driver_dir, ignore_errors=True)
        removed: list[str] = []
        for prefix in shm_prefixes:
            d, base = os.path.split(prefix)
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if name.startswith(base):
                    p = os.path.join(d, name)
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        os.unlink(p)
                    removed.append(p)
        left = []
        for prefix in shm_prefixes:
            d, base = os.path.split(prefix)
            if os.path.isdir(d):
                left += [os.path.join(d, n) for n in os.listdir(d) if n.startswith(base)]
        if st:
            left += [w.name for w in st.workers if w.proc.poll() is None]
            if st.driver and st.driver.poll() is None:
                left.append("driver")
        return {"killed": killed, "removed": removed, "left": left}


# ---------------------------------------------------------------- client


class AgentClient:
    """One TCP connection to an agent; request() returns the reply or raises AgentError."""

    def __init__(self, addr: str = "127.0.0.1", port: int = 7000, timeout_s: float = 5.0):
        self.addr, self.port = addr, port
        self.sock = socket.create_connection((addr, port), timeout=timeout_s)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.sock.makefile("rw", encoding="utf-8", newline="\n")

    def request(self, op: str, run_id: str | None = None, timeout_s: float = 60.0, **kw: Any) -> dict[str, Any]:
        self.sock.settimeout(timeout_s)
        self.f.write(json.dumps({"op": op, "run_id": run_id, **kw}) + "\n")
        self.f.flush()
        line = self.f.readline()
        if not line:
            raise AgentError(f"agent closed the connection during {op}")
        reply = json.loads(line)
        if reply.get("run_id") != run_id:
            raise AgentError(f"reply for run {reply.get('run_id')!r} while waiting for {run_id!r} ({op})")
        if not reply.get("ok"):
            raise AgentError(reply.get("error") or f"{op} failed")
        return reply

    def close(self) -> None:
        try:
            self.f.close()
            self.sock.close()
        except OSError:
            pass


def reachable(addr: str, port: int) -> bool:
    try:
        with socket.create_connection((addr, port), timeout=0.3):
            return True
    except OSError:
        return False


def spawn_local(port: int, cpu: int | None, log: Path) -> subprocess.Popen:
    """Starts `ct agent` in the background and waits until it listens."""
    import sys

    cmd = [sys.executable, "-m", "ct.cli", "agent", "--port", str(port)]
    if cpu is not None:
        cmd += ["--cpu", str(cpu)]
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join([root, str(Path(root) / "hostinv"), env.get("PYTHONPATH", "")])
    log.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(cmd, stdout=log.open("a"), stderr=subprocess.STDOUT, env=env, start_new_session=True)
    deadline = time.monotonic() + 15
    while not reachable("127.0.0.1", port):
        if proc.poll() is not None:
            raise AgentError(f"ct agent exited ({proc.returncode}); see {log}")
        if time.monotonic() > deadline:
            proc.kill()
            raise AgentError(f"ct agent did not listen on {port} within 15 s; see {log}")
        time.sleep(0.05)
    return proc
