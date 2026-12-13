"""wbench CLI: validate, plan, run, show, host."""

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
from .plan import estimate_s, skip_reason
from .suite import SuiteError, expand, fmt_size, load_suite

app = typer.Typer(add_completion=False, no_args_is_help=True, help="wbench: fastest way to write messages into shared memory.")
console = Console()

OutputOpt = Annotated[
    str, typer.Option("--output", envvar="WBENCH_OUTPUT", help="rich (tables) or classic (plain lines).")
]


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


def _host_for_plan(suite) -> dict[str, Any]:
    from .runner import core_binary

    try:
        binary = core_binary()
    except FileNotFoundError:
        binary = None
    return hostmod.collect(binary, suite.host.model_dump())


@app.command()
def validate(suite_file: Path) -> None:
    """Schema check with file:line errors.

    Example: wbench validate testsuites/write-1g.yaml
    """
    suite, _, runs = _load(suite_file)
    console.print(f"ok: {suite.name}: {len(suite.groups)} groups, {len(runs)} runs")


@app.command()
def plan(suite_file: Path, output: OutputOpt = "rich", show_all: bool = typer.Option(False, "--all", help="List every run.")) -> None:
    """Expand: run count, skipped runs + reasons, estimated time.

    Example: wbench plan testsuites/write-1g.yaml
    """
    suite, _, runs = _load(suite_file)
    host = _host_for_plan(suite)
    cfg = suite.host.model_dump()
    rows = []
    total_s = 0.0
    skipped = 0
    by_reason: dict[str, int] = {}
    for r in runs:
        reason = skip_reason(r, host, cfg)
        est = 0.0 if reason else estimate_s(r)
        total_s += est
        if reason:
            skipped += 1
            by_reason[reason] = by_reason.get(reason, 0) + 1
        rows.append((r, reason, est))
    writer = host["writer"]
    if _classic(output):
        for r, reason, est in rows:
            if show_all or reason:
                p = r.params
                print(f"{r.id} {','.join(r.groups)} {p['method']} {fmt_size(p['msg_size'])} {p['create']} {p['pages']} "
                      f"{p['prefault']} {'skipped: ' + reason if reason else f'{est:.1f}s'}")
        for reason, n in by_reason.items():
            print(f"skip x{n}: {reason}")
        print(f"{len(runs)} runs, {len(runs) - skipped} to run, {skipped} skipped, est {total_s / 60:.1f} min, writer cpu {writer['cpu']}")
        return
    if show_all:
        t = Table(title=f"{suite.name}: runs")
        for c in ("id", "group", "method", "size", "create", "pages", "prefault", "pattern", "fence", "status"):
            t.add_column(c)
        for r, reason, est in rows:
            p = r.params
            t.add_row(r.id, ",".join(r.groups), p["method"], fmt_size(p["msg_size"]), p["create"], p["pages"], p["prefault"],
                      p["pattern"], p.get("fence") or "", f"[yellow]skipped: {reason}[/]" if reason else f"{est:.1f} s")
        console.print(t)
    t = Table(title="skipped runs by reason")
    t.add_column("runs", justify="right")
    t.add_column("reason")
    for reason, n in sorted(by_reason.items(), key=lambda x: -x[1]):
        t.add_row(str(n), reason)
    console.print(t)
    console.print(
        f"[bold]{len(runs)}[/] runs: [green]{len(runs) - skipped}[/] to run, [yellow]{skipped}[/] skipped; "
        f"estimated [bold]{total_s / 60:.1f} min[/]; writer cpu {writer['cpu']} (L3 group {writer.get('l3_group')})"
    )


@app.command()
def run(
    suite_file: Path,
    only: Annotated[Optional[str], typer.Option(help="Comma-separated run ids (or their 6-hex hashes).")] = None,
    force: Annotated[bool, typer.Option(help="Re-run runs already ok.")] = False,
    results: Annotated[Path, typer.Option(help="Results root.")] = Path("results"),
    output: OutputOpt = "rich",
) -> None:
    """Run a testsuite; live table of results.

    Example: wbench run testsuites/smoke.yaml --results results
    """
    from .runner import run_suite

    suite, text, runs = _load(suite_file)
    only_set = set(only.split(",")) if only else None
    classic = _classic(output)
    rows: list[dict] = []

    def fmt(v, spec):
        return format(v, spec) if isinstance(v, (int, float)) else "-"

    table = Table(title=f"{suite.name}")
    for c in ("id", "method", "size", "create", "pages", "steady GB/s", "ns/msg", "first-touch GB/s", "status"):
        table.add_column(c, justify="right" if c in ("size", "steady GB/s", "ns/msg", "first-touch GB/s") else "left")

    from rich.live import Live

    live = None if classic else Live(table, console=console, refresh_per_second=4, vertical_overflow="visible")

    def on_result(line: dict) -> None:
        rows.append(line)
        st = line["status"] + (f": {line['reason']}" if line.get("reason") and not line["status"].startswith("ok") else "")
        vals = (line["id"], line["method"], fmt_size(line["size"]), line["create"], line["pages"], fmt(line.get("gbps"), ".2f"),
                fmt(line.get("ns_msg"), ".1f"), fmt(line.get("ft_gbps"), ".2f"), st)
        if classic:
            print(" ".join(str(v) for v in vals), flush=True)
        else:
            color = "green" if line["status"].startswith("ok") else "yellow" if line["status"] == "skipped" else "red"
            table.add_row(*vals[:-1], f"[{color}]{st}[/]")

    if live:
        live.start()
    try:
        suite_dir = run_suite(suite_file, text, suite.name, runs, suite.host.model_dump(), results, only_set, force, on_result)
    finally:
        if live:
            live.stop()
    n_ok = sum(r["status"].startswith("ok") for r in rows)
    n_skip = sum(r["status"] == "skipped" for r in rows)
    n_fail = len(rows) - n_ok - n_skip
    console.print()
    print(f"{suite_dir}: {n_ok} ok, {n_skip} skipped, {n_fail} failed")
    if n_fail:
        raise typer.Exit(1)


@app.command()
def show(
    suite_dir: Path,
    best_by: Annotated[Optional[str], typer.Option("--best-by", help="Print the winning method per value of this column.")] = None,
    where: Annotated[Optional[list[str]], typer.Option("--where", help="Filter col=value (repeatable).")] = None,
    output: OutputOpt = "rich",
) -> None:
    """Table from runs.csv; --best-by msg_size prints the winning method per size.

    Example: wbench show results/write-1g --best-by msg_size --where pages=4k
    """
    df = pl.read_csv(suite_dir / "runs.csv", infer_schema_length=None)
    for w in where or []:
        k, v = w.split("=", 1)
        if k not in df.columns:
            raise typer.BadParameter(f"no column {k!r}")
        df = df.filter(pl.col(k).cast(pl.Utf8) == v)
    ok = df.filter(pl.col("status") == "ok")
    if "headline_valid" in ok.columns:
        ok = ok.filter(pl.col("headline_valid").cast(pl.Utf8).str.to_lowercase() == "true")
    if best_by:
        best = (
            ok.sort("gb_per_s_median", descending=True, nulls_last=True)
            .group_by(best_by, maintain_order=True)
            .first()
            .sort(best_by)
        )
        cols = [best_by, "method", "pattern", "create", "pages", "fence", "gb_per_s_median", "ns_per_msg_median", "cycles_per_byte"]
        df_show = best.select([c for c in cols if c in best.columns])
        title = f"best method by {best_by}"
    else:
        cols = ["run_id", "method", "msg_size", "pattern", "create", "pages", "prefault", "fence", "status",
                "gb_per_s_median", "ns_per_msg_median", "ft_gb_per_s_median", "huge_bytes", "truncated"]
        df_show = df.select([c for c in cols if c in df.columns])
        title = str(suite_dir)
    if _classic(output):
        print(df_show.write_csv(separator=" "), end="")
        return
    t = Table(title=title)
    for c in df_show.columns:
        t.add_column(c, justify="right" if df_show[c].dtype.is_numeric() else "left")
    for row in df_show.iter_rows():
        t.add_row(*[f"{v:.3g}" if isinstance(v, float) else ("" if v is None else str(v)) for v in row])
    console.print(t)


@app.command()
def host(
    as_json: Annotated[bool, typer.Option("--json", help="Print host.json.")] = False,
    cpu: Annotated[str, typer.Option(help="auto or a cpu number.")] = "auto",
) -> None:
    """Print what host.json would contain; warn on noisy settings, with the fix.

    Example: wbench host --json > host.json
    """
    from .runner import core_binary

    try:
        binary = core_binary()
    except FileNotFoundError:
        binary = None
    facts = hostmod.collect(binary, {"cpu": cpu})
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
    t.add_row("writer cpu", f"{facts['writer']['cpu']} (L3 group {facts['writer'].get('l3_group')}, {facts['writer']['how']})")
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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
