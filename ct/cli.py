"""ct CLI: validate, plan, run, show, host, tests, pack, check-pack."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any, Optional

import polars as pl
import typer
from rich.console import Console
from rich.table import Table

from . import host as hostmod
from .kinds import KINDS
from .plan import estimate_s, skip_reason
from .sizes import fmt_size
from .suite import SuiteError, expand, load_suite

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="ct: CPU tests driven by YAML testsuites (test kinds: " + ", ".join(KINDS) + ").",
)
console = Console()

OutputOpt = Annotated[str, typer.Option("--output", envvar="CT_OUTPUT", help="rich (tables) or classic (plain lines).")]


def _classic(output: str) -> bool:
    return output == "classic"


def _load(path: Path):
    try:
        suite, text = load_suite(path)
        runs = expand(suite)
    except SuiteError as e:
        for err in e.errors:
            console.print(f"[red]{err}[/red]" if sys.stdout.isatty() else err, highlight=False)
        raise typer.Exit(1) from None
    return suite, text, runs


def _binary() -> str | None:
    from .runner import core_binary

    try:
        return core_binary()
    except FileNotFoundError:
        return None


def _desc(run) -> dict[str, Any]:
    return KINDS[run.test].describe(run.params)


@app.command()
def tests() -> None:
    """List the test kinds a testsuite can use (`test:` key).

    Example: ct tests
    """
    t = Table(title="test kinds")
    for c in ("test", "about", "required keys", "own keys"):
        t.add_column(c)
    for k in KINDS.values():
        t.add_row(k.name, k.about, ", ".join(k.required), ", ".join(sorted(k.params.model_fields)))
    console.print(t)


@app.command()
def validate(suite_file: Path) -> None:
    """Schema check with file:line errors.

    Example: ct validate testsuites/003_1x0_write-128m.yaml
    """
    suite, _, runs = _load(suite_file)
    by_test: dict[str, int] = {}
    for r in runs:
        by_test[r.test] = by_test.get(r.test, 0) + 1
    print(f"ok: {suite.name}: {len(suite.groups)} groups, {len(runs)} runs ({', '.join(f'{k} {v}' for k, v in by_test.items())})")


@app.command()
def plan(
    suite_file: Path,
    output: OutputOpt = "rich",
    show_all: bool = typer.Option(False, "--all", help="List every run."),
) -> None:
    """Expand: run count, skipped runs + reasons, estimated time.

    Example: ct plan testsuites/003_1x0_write-128m.yaml --all
    """
    suite, _, runs = _load(suite_file)
    cfg = suite.host.model_dump()
    host = hostmod.collect(_binary(), cfg)
    rows = []
    total_s = 0.0
    by_reason: dict[str, int] = {}
    for r in runs:
        reason = skip_reason(r, host, cfg)
        est = 0.0 if reason else estimate_s(r)
        total_s += est
        if reason:
            by_reason[reason] = by_reason.get(reason, 0) + 1
        rows.append((r, reason, est))
    skipped = sum(by_reason.values())
    writer = host["writer"]
    # per group: runs, to run, time, and its description
    per_group: dict[str, list[float]] = {g.name: [0, 0, 0.0] for g in suite.groups}
    for r, reason, est in rows:
        for gname in r.groups:
            c = per_group.setdefault(gname, [0, 0, 0.0])
            c[0] += 1
            c[1] += 0 if reason else 1
            c[2] += est
    gdesc = {g.name: g.description or "" for g in suite.groups}
    if _classic(output):
        print(f"{suite.name}: {' '.join((suite.description or '').split())}")
        for gname, (n, todo, est) in per_group.items():
            print(f"  {gname}: {n} runs, {int(todo)} to run, {est / 60:.1f} min  {gdesc.get(gname, '')}")
        for r, reason, est in rows:
            if show_all or reason:
                d = _desc(r)
                print(f"{r.id} {r.test} {','.join(r.groups)} {d['what']} {fmt_size(d['size'])} {d['where']} "
                      f"{'skipped: ' + reason if reason else f'{est:.1f}s'}")
        for reason, n in by_reason.items():
            print(f"skip x{n}: {reason}")
        print(f"{len(runs)} runs, {len(runs) - skipped} to run, {skipped} skipped, est {total_s / 60:.1f} min, cpu {writer['cpu']}")
        return
    console.print(f"[bold]{suite.name}[/]: {' '.join((suite.description or '').split())}")
    t = Table(title="groups")
    for c, j in (("group", "left"), ("runs", "right"), ("to run", "right"), ("min", "right"), ("description", "left")):
        t.add_column(c, justify=j)
    for gname, (n, todo, est) in per_group.items():
        t.add_row(gname, str(int(n)), str(int(todo)), f"{est / 60:.1f}", gdesc.get(gname, ""))
    console.print(t)
    if show_all:
        t = Table(title=f"{suite.name}: runs")
        for c in ("id", "test", "group", "what", "size", "where", "status"):
            t.add_column(c)
        for r, reason, est in rows:
            d = _desc(r)
            t.add_row(r.id, r.test, ",".join(r.groups), str(d["what"]), fmt_size(d["size"]), str(d["where"]),
                      f"[yellow]skipped: {reason}[/]" if reason else f"{est:.1f} s")
        console.print(t)
    if by_reason:
        t = Table(title="skipped runs by reason")
        t.add_column("runs", justify="right")
        t.add_column("reason")
        for reason, n in sorted(by_reason.items(), key=lambda x: -x[1]):
            t.add_row(str(n), reason)
        console.print(t)
    console.print(
        f"[bold]{len(runs)}[/] runs: [green]{len(runs) - skipped}[/] to run, [yellow]{skipped}[/] skipped; "
        f"estimated [bold]{total_s / 60:.1f} min[/]; cpu {writer['cpu']} (L3 group {writer.get('l3_group')})"
    )


@app.command()
def run(
    suite_file: Path,
    only: Annotated[Optional[str], typer.Option(help="Comma-separated run ids (or their 6-hex hashes).")] = None,
    force: Annotated[bool, typer.Option(help="Re-run runs already ok.")] = False,
    results: Annotated[Path, typer.Option(help="Results root.")] = Path("results"),
    no_spawn: Annotated[bool, typer.Option("--no-spawn", help="Never start a local ct agent (ring runs need one).")] = False,
    output: OutputOpt = "rich",
) -> None:
    """Run a testsuite; live table of results.

    Example: ct run testsuites/000_mix_smoke.yaml --results results
    """
    from rich.live import Live

    from .runner import run_suite

    suite, text, runs = _load(suite_file)
    only_set = set(only.split(",")) if only else None
    classic = _classic(output)
    rows: list[dict] = []

    table = Table(title=suite.name)
    for c in ("id", "test", "what", "size", "where", "result", "", "status"):
        table.add_column(c, justify="right" if c == "size" else "left")
    live = None if classic else Live(table, console=console, refresh_per_second=4, vertical_overflow="visible")

    def on_result(line: dict) -> None:
        rows.append(line)
        st = line["status"] + (f": {line['reason']}" if line.get("reason") and not line["status"].startswith("ok") else "")
        vals = (line["id"], line["test"], str(line["what"]), fmt_size(line["size"]), str(line["where"]), line["result"],
                line["extra"], st)
        if classic:
            print(" ".join(v for v in vals if v), flush=True)
        else:
            color = "green" if line["status"].startswith("ok") else "yellow" if line["status"] == "skipped" else "red"
            table.add_row(*vals[:-1], f"[{color}]{st}[/]")

    def on_inventory(inv, changes) -> None:
        warn = [c for c in inv.checks if c.level != "info"]
        msg = f"inventory {inv.host} {inv.hashes['all']}: results/{suite.name}/hosts/{inv.host}.json"
        if classic:
            print(msg + "".join(f"\n  {c.level}: {c.id}: {c.message} -> {c.fix}" for c in warn), flush=True)
            for e in changes:
                print(f"  changed since last run ({e.severity}): {e.path}: {e.a} -> {e.b}", flush=True)
        else:
            console.print(f"[dim]{msg}[/]")
            for c in warn:
                console.print(f"[yellow]{c.level}[/] {c.id}: {c.message} [dim]-> {c.fix}[/]", highlight=False)
            for e in changes:
                console.print(f"[red]changed since last run[/] ({e.severity}) {e.path}: {e.a} -> {e.b}", highlight=False)

    on_inventory_cb = on_inventory
    if live:
        live.start()
    try:
        suite_dir = run_suite(suite_file, text, suite.name, runs, suite.host.model_dump(), results, only_set, force,
                              on_result, on_inventory_cb, no_spawn=no_spawn)
    finally:
        if live:
            live.stop()
    n_ok = sum(r["status"].startswith("ok") for r in rows)
    n_skip = sum(r["status"] == "skipped" for r in rows)
    n_fail = len(rows) - n_ok - n_skip
    print(f"{suite_dir}: {n_ok} ok, {n_skip} skipped, {n_fail} failed")
    if n_fail:
        raise typer.Exit(1)


@app.command()
def show(
    suite_dir: Path,
    test: Annotated[Optional[str], typer.Option("--test", help="Only this test kind (default: each kind in turn).")] = None,
    best_by: Annotated[Optional[str], typer.Option("--best-by", help="Best run per value of this column, by the kind's headline metric.")] = None,
    where: Annotated[Optional[list[str]], typer.Option("--where", help="Filter col=value (repeatable).")] = None,
    output: OutputOpt = "rich",
) -> None:
    """Table from runs.csv, one per test kind; --best-by msg_size prints the winning method per size.

    Example: ct show results/write-128m --best-by msg_size --where pages=4k
    """
    df = pl.read_csv(suite_dir / "runs.csv", infer_schema_length=None)
    if "test" not in df.columns:
        df = df.with_columns(pl.lit("write").alias("test"))
    for w in where or []:
        k, v = w.split("=", 1)
        if k not in df.columns:
            raise typer.BadParameter(f"no column {k!r}")
        df = df.filter(pl.col(k).cast(pl.Utf8) == v) if v else df.filter(pl.col(k).is_null())
    for name in [test] if test else [t for t in KINDS if t in df["test"].unique().to_list()]:
        kind = KINDS[name]
        d = df.filter(pl.col("test") == name)
        if best_by:
            ok = d.filter(pl.col("status") == "ok")
            if "headline_valid" in ok.columns:
                ok = ok.filter(pl.col("headline_valid").cast(pl.Utf8).str.to_lowercase() == "true")
            if best_by not in ok.columns:
                continue
            best = (
                ok.sort(kind.metric, descending=kind.higher_is_better, nulls_last=True)
                .group_by(best_by, maintain_order=True)
                .first()
                .sort(best_by)
            )
            cols = [best_by] + [c for c in ("run_id",) + kind.table_cols if c != best_by]
            d_show = best.select([c for c in cols if c in best.columns])
            title = f"{name}: best by {best_by} ({kind.metric})"
        else:
            cols = ("run_id", "status") + kind.table_cols
            d_show = d.select([c for c in cols if c in d.columns])
            title = f"{suite_dir} [{name}]"
        if _classic(output):
            print(f"# {title}")
            print(d_show.write_csv(separator=" "), end="")
            continue
        t = Table(title=title)
        for c in d_show.columns:
            t.add_column(c, justify="right" if d_show[c].dtype.is_numeric() else "left")
        for row in d_show.iter_rows():
            t.add_row(*[f"{v:.3g}" if isinstance(v, float) else ("" if v is None else str(v)) for v in row])
        console.print(t)


@app.command()
def host(
    as_json: Annotated[bool, typer.Option("--json", help="Print host.json.")] = False,
    cpu: Annotated[str, typer.Option(help="auto or a cpu number.")] = "auto",
) -> None:
    """Print what host.json would contain; warn on noisy settings, with the fix.

    Example: ct host --json > host.json
    """
    facts = hostmod.collect(_binary(), {"cpu": cpu})
    if as_json:
        print(json.dumps(facts, indent=1, default=str))
        return
    c, m, k, f = facts["cpu"], facts["memory"], facts["kernel"], facts["frequency"]
    t = Table(title=f"host {facts['hostname']} ({facts['hash']})", show_header=False)
    t.add_column("k")
    t.add_column("v")
    t.add_row("cpu", f"{c['model']} microcode {c['microcode']}")
    t.add_row("flags", " ".join(fl for fl, on in c["flags"].items() if on))
    t.add_row("L3 groups", "; ".join(",".join(map(str, g)) for g in facts["topology"]["l3_groups"]))
    t.add_row("test cpu", f"{facts['writer']['cpu']} (L3 group {facts['writer'].get('l3_group')}, {facts['writer']['how']})")
    t.add_row("frequency", f"{f['driver']} governor={f['governor']} epp={f['epp']} boost={f['boost']}")
    t.add_row("huge pages", ", ".join(f"{s}: {v['nr']} ({v['free']} free)" for s, v in m["hugepages"].items()))
    t.add_row("hugetlbfs", ", ".join(f"{h['dir']} {h['pagesize']}{'' if h['writable'] else ' (ro)'}" for h in m["hugetlbfs"]))
    t.add_row("THP", f"enabled {m['thp_enabled']} | shmem {m['thp_shmem_enabled']}")
    t.add_row("/dev/shm", str(m["dev_shm_options"]))
    t.add_row("memlock", "unlimited" if m["memlock_bytes"] is None else str(m["memlock_bytes"]))
    t.add_row("hugetlb_shm_group", str(m["hugetlb_shm_group"]))
    t.add_row("kernel", f"{k['release']} paranoid={k['perf_event_paranoid']} rdpmc={k['rdpmc']}")
    g = facts["glibc"]
    t.add_row("glibc", f"{g.get('version')} nt_threshold={g.get('x86_non_temporal_threshold')} tunables_env={g.get('GLIBC_TUNABLES')}")
    t.add_row("build", json.dumps(facts["build"]))
    t.add_row("perf events", json.dumps(facts["perf_events"]))
    t.add_row("temps", json.dumps(facts["temps"]))
    console.print(t)
    for w in hostmod.warnings(facts):
        console.print(f"[yellow]warn:[/] {w}", highlight=False)
    import hostinv

    inv = hostinv.collect(sudo=False)
    for c in inv.checks:
        console.print(f"[cyan]hostinv {c.level}:[/] {c.id}: {c.message} [dim]-> {c.fix}[/]", highlight=False)
    console.print(f"[dim]hostinv hashes {inv.hashes}; full inventory: hostinv show[/]")


@app.command()
def pack(
    suite_dirs: Annotated[list[Path], typer.Argument(help="Result folders, e.g. results/latency results/write-ring.")],
    out: Annotated[Path, typer.Option(help="Where to write the archive.")] = Path("dist"),
    with_blocks: Annotated[bool, typer.Option("--with-blocks", help="Include per-block time series (large).")] = False,
    with_perf: Annotated[bool, typer.Option("--with-perf", help="Include perf.data.")] = False,
    no_source: Annotated[bool, typer.Option("--no-source", help="Leave out the source tree.")] = False,
    name: Annotated[Optional[str], typer.Option(help="Archive name (default: ct-<suites>-<host>-<date>-<commit>).")] = None,
) -> None:
    """Package results into one self-contained .tar.xz: results, host inventory, source, checksums.

    Example: ct pack results/latency results/write-ring --out dist
    """
    from .pack import check_pack, pack as do_pack

    for d in suite_dirs:
        if not (d / "testsuite.yaml").exists():
            raise typer.BadParameter(f"{d} is not a ct result folder (no testsuite.yaml)")
        if not (d / "hosts").is_dir():
            console.print(f"[yellow]{d}: no hosts/ inventory (results from before hostinv); packed without[/]")
    path, meta = do_pack(suite_dirs, out, with_blocks, with_perf, not no_source, name)
    n, problems = check_pack(path)
    console.print(f"wrote {path}: {meta['files']} files, {meta['bytes'] / 1e6:.1f} MB; manifest ok ({n} files)"
                  if not problems else f"[red]{path}: {problems[:5]}[/]")
    if meta["left_out"]:
        console.print(f"[dim]left out: {meta['left_out']} (--with-blocks / --with-perf to include)[/]")
    if problems:
        raise typer.Exit(1)


@app.command("check-pack")
def check_pack_cmd(archive: Path) -> None:
    """Verify a packed archive against its MANIFEST.sha256.

    Example: ct check-pack dist/ct-latency-n1n1-20261213-1200-abc1234.tar.xz
    """
    from .pack import check_pack

    n, problems = check_pack(archive)
    for p in problems:
        console.print(f"[red]{p}[/]")
    console.print(f"{archive}: {n} files, {'ok' if not problems else f'{len(problems)} problems'}")
    if problems:
        raise typer.Exit(1)




@app.command()
def agent(
    port: Annotated[int, typer.Option(help="Control port.")] = 7000,
    cpu: Annotated[Optional[str], typer.Option(help="CPU to pin the agent to (auto = last physical core of the last L3 group).")] = "auto",
    bind: Annotated[str, typer.Option(help="Address to listen on.")] = "127.0.0.1",
    work_dir: Annotated[Optional[Path], typer.Option(help="Where workers write (default /tmp/ct-agent-<uid>).")] = None,
) -> None:
    """Run a node agent: spawns, pins and collects ring workers (JSON lines over TCP).

    Example: ct agent --port 7000 --cpu auto
    """
    from . import placement as plc
    from .agent import Agent

    c = plc.agent_cpu(hostmod.topology(), cpu) if cpu is not None else None
    print(f"ct agent on {bind}:{port}, cpu {c}", flush=True)
    Agent(port=port, cpu=c, bind=bind, work_dir=work_dir).serve()


@app.command()
def topology(
    suite_file: Annotated[Optional[Path], typer.Argument(help="Optional testsuite: show its host settings' placements.")] = None,
    writers: int = 1,
    readers: int = 1,
) -> None:
    """L3 groups, SMT pairs, NUMA, and the CPUs each placement would use.

    Example: ct topology --writers 2 --readers 4
    """
    from . import placement as plc

    topo = hostmod.topology()
    cfg = load_suite(suite_file)[0].host.model_dump() if suite_file else {}
    t = Table(title="L3 groups")
    for c in ("group", "physical cores (first thread)", "all CPUs"):
        t.add_column(c)
    for i, (g, cores) in enumerate(zip(topo["l3_groups"], topo["physical_cores_by_l3"], strict=False)):
        t.add_row(str(i), ",".join(map(str, cores)), ",".join(map(str, g)))
    console.print(t)
    pairs = sorted({tuple(v) for v in topo["smt_siblings"].values() if len(v) > 1})
    console.print(f"SMT pairs: {len(pairs)}, e.g. {pairs[:4]}   NUMA: {topo.get('numa_nodes')}")
    console.print(f"agent cpu: {plc.agent_cpu(topo, cfg.get('agent_cpu', 'auto'))}")
    t = Table(title=f"ring placements, {writers} writer(s) x {readers} reader(s)")
    for c in ("placement", "writers", "readers", "L3 (w / r)", "note"):
        t.add_column(c)
    for name in ("same_l3", "cross_l3", "spread", "smt_sibling"):
        try:
            pl = plc.place_ring({"placement": name, "writers": writers, "readers": readers}, topo, cfg)
            t.add_row(name, ",".join(map(str, pl["writers"])), ",".join(map(str, pl["readers"])),
                      f"{pl['writer_l3']} / {pl['reader_l3']}", "")
        except plc.NoFit as e:
            t.add_row(name, "-", "-", "-", f"[yellow]skipped: {e}[/]")
    console.print(t)
    t = Table(title="c2c pairs")
    for c in ("placement", "cpu_a", "cpu_b"):
        t.add_column(c)
    for name in ("same_l3", "cross_l3", "smt_sibling"):
        try:
            pl = plc.place_c2c({"placement": name}, topo, cfg)
            t.add_row(name, str(pl["cpu_a"]), str(pl["cpu_b"]))
        except plc.NoFit as e:
            t.add_row(name, "-", f"[yellow]{e}[/]")
    console.print(t)


@app.command("run-info")
def run_info(run_dir: Path) -> None:
    """One run: params, CPUs, metrics, the e2e = lag + wait + transit check, flags.

    Example: ct run-info results/smoke/r0012-1a2b3c
    """
    rj = json.loads((run_dir / "run.json").read_text())
    console.print(f"[bold]{rj['run_id']}[/] {rj.get('test')} [{'green' if rj.get('status') == 'ok' else 'red'}]"
                  f"{rj.get('status')}[/] {rj.get('reason') or ''}")
    console.print("groups: " + ", ".join(rj.get("groups", [])))
    t = Table(title="params")
    t.add_column("key")
    t.add_column("value")
    for k, v in sorted(rj.get("params", {}).items()):
        t.add_row(k, fmt_size(v) if k in ("bytes", "warmup_bytes", "ring_bytes", "window", "term_length") else str(v))
    console.print(t)
    pl = rj.get("placement")
    if pl:
        console.print(f"writers {pl['writers']} (L3 {pl['writer_l3']})  readers {pl['readers']} (L3 {pl['reader_l3']})"
                      f"  driver {pl['driver']}  agent {pl.get('agent')}")
    if rj.get("geometry"):
        console.print("sizes: " + ", ".join(f"{k}={v}" for k, v in rj["geometry"].items()))
    core = rj.get("core") or {}
    rows = core.get("repeats") or []
    if rows:
        row = rows[0]
        t = Table(title="latency (ns)")
        for c in ("metric", "p50", "p90", "p99", "p999", "max", "mean"):
            t.add_column(c, justify="right")
        for m in ("e2e", "transit", "wait", "lag"):
            t.add_row(m, *[f"{row[f'{m}_{q}']:.0f}" if isinstance(row.get(f"{m}_{q}"), (int, float)) else ""
                           for q in ("p50", "p90", "p99", "p999", "max", "mean")])
        console.print(t)
        console.print(f"tx {row.get('tx_msgs_per_s', 0) / 1e6:.2f} M msg/s ({row.get('tx_gb_per_s', 0):.2f} GB/s)  "
                      f"rx {row.get('rx_msgs_per_s', 0) / 1e6:.2f} M msg/s ({row.get('rx_gb_per_s', 0):.2f} GB/s)  "
                      f"backpressure {row.get('backpressure')}  lost {row.get('lost')}  corrupt {row.get('corrupt')}")
        if "identity_err_ns" in row:
            ok = row.get("identity_ok")
            console.print(f"e2e = lag + wait + transit (means): {row['e2e_mean']:.1f} vs "
                          f"{row['lag_mean']:.1f} + {row['wait_mean']:.1f} + {row['transit_mean']:.1f} "
                          f"-> err {row['identity_err_ns']:.1f} ns [{'green' if ok else 'red'}]{'ok' if ok else 'FAIL'}[/]")
        if row.get("rate_note"):
            console.print(f"[dim]{row['rate_note']}[/]")
        console.print(f"flags: {row.get('flags') or 'none'}")
    elif rj.get("core"):
        console.print_json(json.dumps(rj["core"].get("repeats")))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
