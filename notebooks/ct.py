import marimo

__generated_with = "0.24.2"
app = marimo.App(width="full", app_title="ct: CPU tests")


@app.cell
def _():
    import gzip
    import json
    import os
    import sys
    from pathlib import Path

    import marimo as mo
    import plotly.graph_objects as go
    import polars as pl
    from plotly.subplots import make_subplots

    REPO = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(REPO))
    from ct.kinds.write import METHODS, NT_METHODS

    RESULTS = Path(os.environ.get("CT_RESULTS", REPO / "results"))
    # same colour per method in every chart
    _palette = [
        "#4e79a7", "#f28e2b", "#e15759", "#76b7b2", "#59a14f", "#edc948", "#b07aa1", "#ff9da7",
        "#9c755f", "#bab0ac", "#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#8c564b", "#17becf",
    ]
    COLORS = {m: _palette[i % len(_palette)] for i, m in enumerate(METHODS)}
    NT_NOTE = "lands in DRAM, not cache"

    def mlabel(m):
        return f"{m} (NT: {NT_NOTE})" if m in NT_METHODS else m

    def size_label(n):
        n = int(n)
        if n >= 1 << 30:
            return f"{n / (1 << 30):g}g"
        if n >= 1 << 20:
            return f"{n / (1 << 20):g}m"
        return f"{n >> 10}k" if n >= 1024 else str(n)

    return COLORS, METHODS, NT_METHODS, NT_NOTE, RESULTS, go, gzip, json, make_subplots, mlabel, mo, pl, size_label


@app.cell
def _(RESULTS, mo):
    _suites = sorted(p.parent.name for p in RESULTS.glob("*/runs.csv"))
    suite_pick = mo.ui.dropdown(
        options=_suites or ["(none)"], value=(("write-128m" if "write-128m" in _suites else _suites[0]) if _suites else "(none)"), label="testsuite"
    )
    mo.md(
        f"# ct: CPU tests\n\nResults in `{RESULTS}`. Test kinds: **latency** (pointer chasing, panel L) and "
        "**write** (shared-memory stores, panels 1-7). Pick a testsuite for the write panels."
    )
    return (suite_pick,)


@app.cell
def _(RESULTS, json, mo, pl, suite_pick):
    mo.stop(suite_pick.value == "(none)", mo.md("No results yet: run `just smoke` or `just run testsuites/003_1x0_write-128m.yaml`."))
    suite_dir = RESULTS / suite_pick.value
    runs_all = pl.read_csv(suite_dir / "runs.csv", infer_schema_length=None)
    if "test" not in runs_all.columns:
        runs_all = runs_all.with_columns(pl.lit("write").alias("test"))
    runs_all = runs_all.filter(pl.col("test") == "write")
    host = json.loads((suite_dir / "host.json").read_text())
    runs_ok = runs_all.filter(
        (pl.col("status") == "ok") & (pl.col("headline_valid").cast(pl.Utf8).str.to_lowercase() == "true")
    )
    return host, runs_all, runs_ok, suite_dir


@app.cell
def _(mo, runs_ok, suite_pick):
    def _opts(col):
        if col not in runs_ok.columns:
            return []
        return sorted(str(v) for v in runs_ok[col].drop_nulls().unique().to_list())

    phase = mo.ui.radio(options=["steady", "first_touch"], value="steady", label="phase")
    pages = mo.ui.multiselect(options=_opts("pages"), value=_opts("pages"), label="pages")
    create = mo.ui.multiselect(options=_opts("create"), value=_opts("create"), label="create")
    pattern = mo.ui.multiselect(options=_opts("pattern"), value=_opts("pattern"), label="pattern")
    fence = mo.ui.multiselect(options=_opts("fence"), value=_opts("fence"), label="fence (NT only)")
    y_ns = mo.ui.switch(label="y = ns per message (instead of GB/s)")
    mo.vstack([mo.hstack([suite_pick, phase, y_ns], justify="start"), mo.hstack([pages, create, pattern, fence], justify="start")])
    return create, fence, pages, pattern, phase, y_ns


@app.cell
def _(create, fence, pages, pattern, phase, pl, runs_ok):
    _df = runs_ok.filter(
        pl.col("pages").cast(pl.Utf8).is_in(pages.value)
        & pl.col("create").cast(pl.Utf8).is_in(create.value)
        & pl.col("pattern").cast(pl.Utf8).is_in(pattern.value)
        & (pl.col("fence").is_null() | pl.col("fence").cast(pl.Utf8).is_in(fence.value))
    )
    ft = phase.value == "first_touch"
    COL = {
        "med": "ft_gb_per_s_median" if ft else "gb_per_s_median",
        "min": "ft_gb_per_s_min" if ft else "gb_per_s_min",
        "max": "ft_gb_per_s_max" if ft else "gb_per_s_max",
    }
    view = _df.with_columns(
        pl.col(COL["med"]).alias("gbps"),
        pl.col(COL["min"]).alias("gbps_min"),
        pl.col(COL["max"]).alias("gbps_max"),
        (pl.col("msg_size") / pl.col(COL["med"])).alias("ns_msg"),  # bytes / (bytes/ns)
    )
    return COL, ft, view


@app.cell
def _(host, mo, runs_all):
    _c, _m, _f, _k = host["cpu"], host["memory"], host["frequency"], host["kernel"]
    _hp = ", ".join(f"{s}: {v['nr']}" for s, v in _m["hugepages"].items())
    _hashes = runs_all["host_hash"].drop_nulls().unique().to_list() if "host_hash" in runs_all.columns else []
    _warn = (
        f"\n\n**warning: runs come from {len(_hashes)} different host settings** ({', '.join(_hashes)})"
        if len(_hashes) > 1
        else ""
    )
    _g = host.get("glibc", {})
    mo.sidebar(
        mo.md(
            f"""### Host
**{_c['model']}**
microcode {_c['microcode']}
writer cpu **{host['writer']['cpu']}** (L3 group {host['writer'].get('l3_group')})
{_f['driver']} / {_f['governor']} / boost {_f['boost']}
huge pages {_hp}
THP shmem `{_m['thp_shmem_enabled']}`
/dev/shm `{_m['dev_shm_options']}`
kernel {_k['release']}
paranoid {_k['perf_event_paranoid']}
glibc {_g.get('version')}
NT threshold {_g.get('x86_non_temporal_threshold')}
build `{host['build'].get('compiler')} {host['build'].get('compiler_version')}` `{host['build'].get('git_commit')}`
host hash `{host['hash']}`{_warn}"""
        )
    )
    return


@app.cell
def _(RESULTS, go, mo, pl, size_label):
    # L. Latency staircase: every latency run under results/, one line per (suite, pages)
    _frames = []
    for _f in sorted(RESULTS.glob("*/runs.csv")):
        _d = pl.read_csv(_f, infer_schema_length=None)
        if "test" in _d.columns and "ns_per_hop_min" in _d.columns:
            _d = _d.filter((pl.col("test") == "latency") & (pl.col("status") == "ok"))
            if _d.height:
                _frames.append(_d.select("buffer_size", "pages", "ns_per_hop_min", "ns_per_hop_max",
                                         "dtlb_miss_per_hop").with_columns(pl.lit(_f.parent.name).alias("suite")))
    mo.stop(not _frames, mo.md("## L. Latency\n\n(no latency runs yet: `just run testsuites/001_0x1_latency.yaml`)"))
    _lat = pl.concat(_frames, how="diagonal_relaxed")
    _fig = go.Figure()
    for (_suite, _pages), _d in sorted(_lat.group_by(["suite", "pages"]), key=lambda kv: kv[0]):
        _d = _d.sort("buffer_size")
        _fig.add_trace(go.Scatter(
            x=_d["buffer_size"].to_list(), y=_d["ns_per_hop_min"].to_list(), mode="lines+markers",
            name=f"{_suite} pages={_pages}",
            error_y=dict(type="data", symmetric=False, array=(_d["ns_per_hop_max"] - _d["ns_per_hop_min"]).to_list(),
                         arrayminus=[0] * _d.height),
            customdata=_d["dtlb_miss_per_hop"].to_list(),
            hovertemplate="%{x} B: %{y:.2f} ns/hop, dTLB miss/hop %{customdata:.3f}",
        ))
    _xs = [x for x in sorted(_lat["buffer_size"].unique().to_list()) if (x & (x - 1)) == 0]
    _fig.update_xaxes(type="log", tickvals=_xs, ticktext=[size_label(x) for x in _xs], title="buffer size")
    _fig.update_yaxes(type="log", title="ns per dependent load (best of repeats)")
    _fig.update_layout(title="L. Load latency: L1 -> L2 -> L3 -> DRAM (error bar up to the worst repeat)", height=520)
    mo.vstack([mo.md("## L. Latency staircase"), _fig])
    return


@app.cell
def _(COLORS, ft, go, mlabel, mo, pl, size_label, view, y_ns):
    # 1. Best method per size
    _best = (
        view.filter(pl.col("gbps").is_not_null())
        .sort("gbps", descending=True)
        .group_by(["method", "msg_size"], maintain_order=True)
        .first()
        .sort(["method", "msg_size"])
    )
    _fig = go.Figure()
    for _m in _best["method"].unique(maintain_order=True).to_list():
        _d = _best.filter(pl.col("method") == _m)
        if y_ns.value:
            _y = _d["ns_msg"].to_list()
            _err = None
        else:
            _y = _d["gbps"].to_list()
            _err = dict(
                type="data",
                symmetric=False,
                array=(_d["gbps_max"] - _d["gbps"]).to_list(),
                arrayminus=(_d["gbps"] - _d["gbps_min"]).to_list(),
            )
        _fig.add_trace(
            go.Scatter(x=_d["msg_size"].to_list(), y=_y, error_y=_err, mode="lines+markers", name=mlabel(_m),
                       line=dict(color=COLORS.get(_m)))
        )
    _xs = sorted(_best["msg_size"].unique().to_list())
    _fig.update_xaxes(type="log", tickvals=_xs, ticktext=[size_label(x) for x in _xs], title="msg_size (header included)")
    _fig.update_yaxes(title="ns per message" if y_ns.value else "GB/s", type="log" if y_ns.value else "linear")
    _fig.update_layout(
        title=f"1. Best configuration per method and size ({'first touch' if ft else 'steady'}); error bars = min / max across repeats",
        height=520,
    )
    mo.vstack([mo.md("## 1. Best method per size"), _fig])
    return


@app.cell
def _(go, mo, pl, size_label, view):
    # 2. Heatmap method x msg_size, winner per column outlined
    _h = (
        view.filter(pl.col("gbps").is_not_null())
        .group_by(["method", "msg_size"])
        .agg(pl.col("gbps").max())
        .pivot(on="msg_size", index="method", values="gbps")
    )
    _sizes = sorted(int(c) for c in _h.columns if c != "method")
    _methods = _h["method"].to_list()
    _z = [[_h.filter(pl.col("method") == m)[str(s)][0] for s in _sizes] for m in _methods]
    _fig = go.Figure(
        go.Heatmap(
            z=_z, x=[size_label(s) for s in _sizes], y=_methods, colorscale="Viridis",
            text=[[f"{v:.1f}" if v is not None else "" for v in row] for row in _z], texttemplate="%{text}",
            colorbar=dict(title="GB/s"),
        )
    )
    for _j in range(len(_sizes)):
        _col = [(r[_j] if r[_j] is not None else -1) for r in _z]
        if _col and max(_col) >= 0:
            _i = _col.index(max(_col))
            _fig.add_shape(type="rect", x0=_j - 0.5, x1=_j + 0.5, y0=_i - 0.5, y1=_i + 0.5, line=dict(color="red", width=3))
    _fig.update_layout(title="2. GB/s by method x msg_size (best config in the filter); red = winner per size",
                       height=40 * len(_methods) + 200)
    mo.vstack([mo.md("## 2. Heatmap"), _fig])
    return


@app.cell
def _(go, make_subplots, mo, pl, runs_ok, size_label):
    # 3. First touch vs steady per (create, pages, prefault) at 64 / 4k / 64k
    _r = runs_ok.filter(pl.col("group").str.contains("regions"))
    mo.stop(_r.height == 0, mo.md("## 3. First touch vs steady\n\n(no `regions` group in this suite)"))
    _r = _r.with_columns(
        (pl.col("create") + " / " + pl.col("pages") + " / " + pl.col("prefault")).alias("cfg")
    )
    _sizes = sorted(_r["msg_size"].unique().to_list())
    _methods = sorted(_r["method"].unique().to_list())
    _fig = make_subplots(rows=len(_sizes), cols=1, shared_xaxes=True, subplot_titles=[f"msg_size {size_label(s)}" for s in _sizes])
    for _i, _s in enumerate(_sizes, start=1):
        _d = _r.filter(pl.col("msg_size") == _s).group_by("cfg").agg(
            pl.col("ft_gb_per_s_median").median(), pl.col("gb_per_s_median").median()
        ).sort("cfg")
        _fig.add_trace(go.Bar(x=_d["cfg"].to_list(), y=_d["ft_gb_per_s_median"].to_list(), name="first touch",
                              marker_color="#e15759", showlegend=_i == 1, legendgroup="ft"), row=_i, col=1)
        _fig.add_trace(go.Bar(x=_d["cfg"].to_list(), y=_d["gb_per_s_median"].to_list(), name="steady",
                              marker_color="#4e79a7", showlegend=_i == 1, legendgroup="st"), row=_i, col=1)
    _fig.update_layout(barmode="group", height=300 * len(_sizes) + 150,
                       title=f"3. First touch vs steady GB/s (median over methods {', '.join(_methods)}); create / pages / prefault")
    _fig.update_yaxes(title="GB/s")
    mo.vstack([mo.md("## 3. First touch vs steady"), _fig])
    return


@app.cell
def _(mo, runs_ok, size_label):
    _opts = {
        f"{r['run_id']}  {r['method']} {size_label(r['msg_size'])} {r['create']}/{r['pages']}/{r['prefault']}"
        + (f" fence={r['fence']}" if r.get("fence") else ""): r["run_id"]
        for r in runs_ok.sort("run_id").iter_rows(named=True)
    }
    # default: a run that faults on first touch (shows the fault cliff), else the first
    _default = next((k for k in _opts if "/none" in k), next(iter(_opts), None))
    run_pick = mo.ui.dropdown(options=_opts, value=_default, label="run", searchable=True)
    run_pick
    return (run_pick,)


@app.cell
def _(go, gzip, make_subplots, mo, pl, run_pick, suite_dir):
    # 4. Time series of one run (Grafana style)
    mo.stop(run_pick.value is None, mo.md("pick a run"))
    _p = suite_dir / run_pick.value / "blocks.csv.gz"
    mo.stop(not _p.exists(), mo.md(f"no blocks for {run_pick.value}"))
    _b = pl.read_csv(gzip.decompress(_p.read_bytes()), infer_schema_length=10000)
    _b = _b.filter(pl.col("repeat") == 0)
    _fig = make_subplots(specs=[[{"secondary_y": True}]])
    _colors = {"first_touch": "#e15759", "warmup": "#bab0ac", "steady": "#4e79a7"}
    for _ph in ("first_touch", "warmup", "steady"):
        _d = _b.filter(pl.col("phase") == _ph)
        if _d.height:
            _fig.add_trace(go.Scattergl(x=(_d["t_ns"] / 1e6).to_list(), y=_d["gb_per_s"].to_list(), mode="markers",
                                        marker=dict(size=3, color=_colors[_ph]), name=f"GB/s {_ph}"), secondary_y=False)
    if "page_faults" in _b.columns and _b["page_faults"].drop_nulls().len():
        _d = _b.filter(pl.col("page_faults").is_not_null())
        _fig.add_trace(go.Scattergl(x=(_d["t_ns"] / 1e6).to_list(), y=_d["page_faults"].to_list(), mode="lines",
                                    line=dict(color="#f28e2b", width=1), name="page faults / block"), secondary_y=True)
    _fig.update_xaxes(title="ms since the first pass started (repeat 0)")
    _fig.update_yaxes(title="GB/s per 1 MiB block", secondary_y=False)
    _fig.update_yaxes(title="page faults per block", secondary_y=True)
    _fig.update_layout(title=f"4. {run_pick.value}: per-block GB/s by phase", height=480)
    mo.vstack([mo.md("## 4. Time series of one run"), _fig])
    return


@app.cell
def _(COL, NT_NOTE, go, mo, pl, runs_ok, size_label):
    # 5. NT fence cost
    _r = runs_ok.filter(pl.col("fence").is_not_null())
    mo.stop(_r.height == 0, mo.md("## 5. NT fence cost\n\n(no NT runs)"))
    _dash = {"per_message": "solid", "per_block": "dash", "end": "dot"}
    _fig = go.Figure()
    for (_m, _f), _d in sorted(_r.group_by(["method", "fence"]), key=lambda kv: kv[0]):
        _d = _d.group_by("msg_size").agg(pl.col(COL["med"]).max()).sort("msg_size")
        _fig.add_trace(go.Scatter(x=_d["msg_size"].to_list(), y=_d[COL["med"]].to_list(), mode="lines+markers",
                                  name=f"{_m} fence={_f}", line=dict(dash=_dash.get(_f, "solid"))))
    _xs = sorted(_r["msg_size"].unique().to_list())
    _fig.update_xaxes(type="log", tickvals=_xs, ticktext=[size_label(x) for x in _xs], title="msg_size")
    _fig.update_yaxes(title="GB/s")
    _fig.update_layout(title=f"5. NT store throughput by sfence policy (NT: {NT_NOTE})", height=480)
    mo.vstack([mo.md("## 5. NT fence cost"), _fig])
    return


@app.cell
def _(mo):
    explain_x = mo.ui.dropdown(options=["dtlb_miss_per_kib", "llc_miss_per_kib", "instructions_per_kib"],
                               value="dtlb_miss_per_kib", label="x")
    return (explain_x,)


@app.cell
def _(COLORS, explain_x, go, mlabel, mo, pl, view):
    # 6. Explain it
    _sym = {"4k": "circle", "thp": "diamond", "2m": "square", "1g": "star"}
    _d = view.filter(pl.col(explain_x.value).is_not_null() & pl.col("gbps").is_not_null())
    _fig = go.Figure()
    for _m in sorted(_d["method"].unique().to_list()):
        _x = _d.filter(pl.col("method") == _m)
        _fig.add_trace(go.Scatter(
            x=_x[explain_x.value].to_list(), y=_x["gbps"].to_list(), mode="markers", name=mlabel(_m),
            marker=dict(color=COLORS.get(_m), size=9, symbol=[_sym.get(p, "circle") for p in _x["pages"].to_list()]),
            text=[f"{r['run_id']} {r['msg_size']} {r['create']}/{r['pages']}" for r in _x.iter_rows(named=True)],
        ))
    _fig.update_xaxes(title=explain_x.value, type="log")
    _fig.update_yaxes(title="GB/s")
    _fig.update_layout(title="6. Counters vs throughput (symbol = pages: circle 4k, diamond thp, square 2m, star 1g)", height=520)
    mo.vstack([mo.md("## 6. Explain it"), explain_x, _fig])
    return


@app.cell
def _(COLORS, go, make_subplots, mo, pl, runs_all):
    # 7. Syscalls and faults
    _r = runs_all.filter(pl.col("status") == "ok")
    _sc = _r.group_by("method").agg(
        pl.col("syscalls_per_msg").max().alias("self"),
        pl.col("syscalls_per_msg_trace").max().alias("trace"),
        (pl.col("ft_page_faults") / (pl.col("region_size") / 2**30)).max().alias("faults_per_gib"),
    ).sort("method")
    _fig = make_subplots(rows=1, cols=2, subplot_titles=["syscalls per message", "first-touch faults per GiB (max over configs)"])
    _fig.add_trace(go.Bar(x=_sc["method"].to_list(), y=_sc["self"].to_list(), name="self-count (hot path)",
                          marker_color="#4e79a7"), row=1, col=1)
    _fig.add_trace(go.Bar(x=_sc["method"].to_list(), y=_sc["trace"].to_list(), name="strace / tracepoint (whole process)",
                          marker_color="#f28e2b"), row=1, col=1)
    _fig.add_trace(go.Bar(x=_sc["method"].to_list(), y=_sc["faults_per_gib"].to_list(), name="faults / GiB",
                          marker_color=[COLORS.get(m) for m in _sc["method"].to_list()], showlegend=False), row=1, col=2)
    _fig.update_yaxes(type="log")
    _fig.update_layout(barmode="group", height=480, title="7. Syscalls and page faults (log y; 0 is not drawn)")
    mo.vstack([mo.md("## 7. Syscalls and faults"), _fig])
    return


if __name__ == "__main__":
    app.run()
