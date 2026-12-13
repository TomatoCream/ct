"""hostinv CLI: show, collect, check, diff, snapshot, topology, dimms."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.console import Console
from rich.table import Table
from rich.tree import Tree

from . import core
from .checks import check as run_checks
from .collectors.memory import meminfo
from .diff import diff as diff_entries
from .diff import exit_code
from .snapshot import snapshot as take_snapshot
from .sources import Sources, is_unavailable

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
console = Console()
LEVEL_STYLE = {"error": "red", "warn": "yellow", "info": "cyan"}
SEV_STYLE = {"breaking": "bold red", "major": "red", "minor": "yellow", "info": "dim"}


def _src() -> Sources:
    """HOSTINV_ROOT points the CLI at a fixture tree (tests)."""
    return Sources(os.environ.get("HOSTINV_ROOT", "/"))


def _tree(label: str, o: Any, tree: Tree | None = None) -> Tree:
    t = tree or Tree(label)
    if isinstance(o, dict) and not is_unavailable(o):
        for k, v in o.items():
            if isinstance(v, dict) and not is_unavailable(v):
                _tree(k, v, t.add(f"[bold]{k}[/]"))
            else:
                t.add(f"{k}: {_fmt(v)}")
    else:
        t.add(_fmt(o))
    return t


def _fmt(v: Any) -> str:
    if is_unavailable(v):
        return f"[dim]unavailable: {v['unavailable']}[/]"
    if isinstance(v, list) and len(v) > 12:
        return f"[{', '.join(map(str, v[:12]))}, … {len(v)} items]"
    return str(v)


def _print_checks(checks: list[Any]) -> None:
    if not checks:
        console.print("[green]checks: nothing to report[/]")
        return
    t = Table(title="checks")
    for c in ("level", "id", "message", "fix"):
        t.add_column(c, overflow="fold")
    for c in checks:
        t.add_row(f"[{LEVEL_STYLE[c.level]}]{c.level}[/]", c.id, c.message, c.fix)
    console.print(t)


def _needs(path: Path | None) -> dict[str, Any]:
    return yaml.safe_load(path.read_text()) or {} if path else {}


@app.command()
def show(
    section: Annotated[str | None, typer.Option(help="Only this section.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Collect and pretty-print; nothing is written.

    Example: hostinv show --section memory
    """
    inv = core.collect(src=_src())
    d = inv.to_json()
    if section:
        if section not in d["sections"]:
            raise typer.BadParameter(f"no section {section!r}; have {', '.join(d['sections'])}")
        body = d["sections"][section]
        if as_json:
            print(json.dumps(body, indent=2, sort_keys=True))
        else:
            console.print(_tree(f"[bold]{section}[/]", body))
        return
    if as_json:
        print(core.dumps(inv), end="")
        return
    console.print(f"[bold]{inv.host}[/]  hashes {inv.hashes}")
    for k, v in d["sections"].items():
        console.print(_tree(f"[bold]{k}[/]", v))
    console.print(_tree("[bold]state[/]", d["state"]))
    _print_checks(inv.checks)


@app.command()
def collect(
    out: Annotated[Path, typer.Option(help="Output directory.")],
    self_test: Annotated[bool, typer.Option("--self-test", help="Run the native probe (~5 s).")] = False,
    cpu: Annotated[int | None, typer.Option(help="CPU for the self-test (default: 2nd core of 1st L3 group).")] = None,
    sysfs_tar: Annotated[bool, typer.Option("--sysfs-tar", help="Also save /sys/devices/system/{cpu,node}.")] = False,
    no_redact: Annotated[bool, typer.Option("--no-redact", help="Keep MACs / IPs / serials (local debugging).")] = False,
    force: Annotated[bool, typer.Option(help="With --no-redact: write inside a git work tree anyway.")] = False,
) -> None:
    """Collect and save <host>.json + <host>.raw/.

    Example: hostinv collect --out results/hosts --self-test
    """
    if no_redact:
        console.print("[yellow]warning: --no-redact keeps MAC / IP addresses and serials[/]")
        r = subprocess.run(["git", "-C", str(out.parent if not out.exists() else out), "rev-parse",
                            "--is-inside-work-tree"], capture_output=True, text=True)
        if r.stdout.strip() == "true" and not force:
            console.print("[red]refusing to write unredacted output inside a git work tree (--force to override)[/]")
            raise typer.Exit(2)
    inv = core.collect(self_test=self_test, self_test_cpu=cpu, src=_src(), redact_output=not no_redact)
    p = core.save(inv, out, sysfs_tar=sysfs_tar)
    console.print(f"wrote {p}  hashes {inv.hashes}")
    _print_checks(inv.checks)


@app.command()
def check(
    file: Annotated[Path | None, typer.Argument(help="Inventory JSON (default: collect live).")] = None,
    needs: Annotated[Path | None, typer.Option(help="YAML of requirements (hugepages_2m: 520, ...).")] = None,
) -> None:
    """Readiness checks; exit 1 if any is an error.

    Example: hostinv check --needs needs.yaml
    """
    inv = core.load(file) if file else core.collect(src=_src())
    cs = run_checks(inv, _needs(needs))
    _print_checks(cs)
    if any(c.level == "error" for c in cs):
        raise typer.Exit(1)


@app.command()
def diff(
    a: Path,
    b: Path,
    show_all: Annotated[bool, typer.Option("--all", help="Also volatile fields (info).")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Differences by severity; exit 0 same / 1 minor / 2 major / 3 breaking.

    Example: hostinv diff results/a/hosts/n1.json results/b/hosts/n1.json
    """
    ia, ib = core.load(a), core.load(b)
    entries = diff_entries(ia, ib, all=show_all)
    if as_json:
        print(json.dumps([e.model_dump() for e in entries], indent=2, default=str))
    else:
        for cat in ("hardware", "platform", "software", "settings"):
            same = ia.hashes.get(cat) == ib.hashes.get(cat)
            console.print(f"{cat:9} {'[green]same[/]' if same else '[red]differs[/]'}")
        if entries:
            t = Table(title=f"{a} vs {b}")
            for c in ("severity", "path", "a", "b"):
                t.add_column(c, overflow="fold")
            for e in entries:
                t.add_row(f"[{SEV_STYLE[e.severity]}]{e.severity}[/]", e.path, _fmt(e.a)[:200], _fmt(e.b)[:200])
            console.print(t)
        else:
            console.print("[green]no differences[/]")
    raise typer.Exit(exit_code(entries))


@app.command()
def snapshot(
    cpus: Annotated[str | None, typer.Option(help="CPUs to report the frequency of: 3,4")] = None,
) -> None:
    """Print the state snapshot (what every benchmark run records)."""
    cl = [int(c) for c in cpus.split(",")] if cpus else None
    print(json.dumps(take_snapshot(cl, _src()), indent=2))


@app.command()
def topology() -> None:
    """L3 groups, SMT pairs, NUMA nodes."""
    t = core.topology(_src())
    if is_unavailable(t):
        console.print(t)
        raise typer.Exit(1)
    tab = Table(title="topology")
    for c in ("L3 group", "physical cores (first thread)", "all CPUs"):
        tab.add_column(c, overflow="fold")
    for i, (g, cores) in enumerate(zip(t["l3_groups"], t["physical_cores_by_l3"], strict=False)):
        tab.add_row(str(i), ",".join(map(str, cores)), ",".join(map(str, g)))
    console.print(tab)
    pairs = sorted({tuple(v) for v in t["smt_siblings"].values() if len(v) > 1})
    console.print(f"SMT {t['smt_control']}: {len(pairs)} pairs, e.g. {pairs[:4]}")
    console.print(f"NUMA: {t['numa_nodes']}")


@app.command()
def dimms() -> None:
    """Save DIMM details once (asks for sudo): ~/.local/share/hostinv/<host>.dmidecode.txt (0600)."""
    src = Sources()
    host = socket.gethostname()
    r = subprocess.run(["sudo", "dmidecode", "-t", "memory"], capture_output=True, text=True)
    if r.returncode != 0:
        console.print(f"[red]dmidecode failed: {r.stderr.strip()}[/]")
        raise typer.Exit(1)
    from . import redact

    src.data_dir.mkdir(parents=True, exist_ok=True)
    p = src.data_dir / f"{host}.dmidecode.txt"
    total = meminfo(src).get("MemTotal", 0)
    p.write_text(f"# hostinv: MemTotal_bytes={total}\n" + redact.text(r.stdout))
    p.chmod(0o600)
    console.print(f"saved {p}")


@app.command("capture-fixture", hidden=True)
def capture_fixture(out: Path, name: Annotated[str, typer.Option(help="Fixture host name.")] = "fixture") -> None:
    """Copy what collect() reads from this machine, redacted, into a fixture tree."""
    core.capture_fixture(out, name)
    console.print(f"wrote {out}")


def main() -> None:
    app()


if __name__ == "__main__":
    sys.exit(main())
