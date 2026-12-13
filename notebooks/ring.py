import marimo

__generated_with = "0.24.2"
app = marimo.App(width="full", app_title="ct: ring latency")


@app.cell
def _():
    import os
    import sys
    from pathlib import Path

    import marimo as mo
    import plotly.graph_objects as go
    import polars as pl
    from plotly.subplots import make_subplots

    REPO = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(REPO))
    RESULTS = Path(os.environ.get("CT_RESULTS", REPO / "results"))
    PLACE_COLORS = {"same_l3": "#4e79a7", "cross_l3": "#e15759", "smt_sibling": "#59a14f", "spread": "#f28e2b",
                    "explicit": "#b07aa1"}
    MEDIA_COLORS = {"shm": "#4e79a7", "aeron_ipc": "#f28e2b", "aeron_udp": "#e15759", "uws": "#59a14f"}

    def size_label(n):
        n = int(n)
        if n >= 1 << 30:
            return f"{n / (1 << 30):g}g"
        if n >= 1 << 20:
            return f"{n / (1 << 20):g}m"
        return f"{n / 1024:g}k" if n >= 1024 else str(n)

    def ns_label(v):
        if v is None:
            return "-"
        v = float(v)
        if v >= 1e6:
            return f"{v / 1e6:.2f} ms"
        if v >= 1e3:
            return f"{v / 1e3:.2f} us"
        return f"{v:.0f} ns"

    def load(suite):
        p = RESULTS / suite / "runs.csv"
        if not p.exists():
            return None
        return pl.read_csv(p, infer_schema_length=None)

    return MEDIA_COLORS, PLACE_COLORS, RESULTS, go, load, make_subplots, mo, ns_label, pl, size_label


@app.cell
def _(RESULTS, load, mo, pl):
    _suites = sorted(p.parent.name for p in RESULTS.glob("*/runs.csv"))
    _ring = []
    for _s in _suites:
        _d = load(_s)
        if _d is not None and "test" in _d.columns and _d.filter(pl.col("test").is_in(["ring", "c2c"])).height:
            _ring.append(_s)
    # every ring / c2c run of every suite: the panels pick their own groups
    _frames = []
    for _s in _ring:
        _d = load(_s).filter(pl.col("test").is_in(["ring", "c2c"])).with_columns(pl.lit(_s).alias("suite"))
        _frames.append(_d)
    allruns = pl.concat(_frames, how="diagonal_relaxed") if _frames else pl.DataFrame()
    _hosts = allruns["host_hash"].drop_nulls().unique().sort().to_list() if allruns.height else []
    host_pick = mo.ui.dropdown(options=_hosts or ["(none)"], value=_hosts[0] if _hosts else "(none)",
                               label="host_hash")
    show_flagged = mo.ui.switch(label="include flagged runs", value=True)
    mo.vstack([
        mo.md(
            f"# ct: ring latency (plan 004)\n\nResults in `{RESULTS}`; ring / c2c suites: "
            f"{', '.join(f'`{s}`' for s in _ring) or '(none: run testsuites/ring-*.yaml)'}.\n\n"
            "**e2e** = recv - sched, **transit** = recv - commit (time in the medium), **wait** = commit - "
            "attempt (blocked), **lag** = attempt - sched. At rate max, e2e is mostly queueing (about window "
            "/ throughput); compare **transit** at a small window with the **c2c** floor."
        ),
        mo.hstack([host_pick, show_flagged], justify="start"),
    ])
    return allruns, host_pick, show_flagged


@app.cell
def _(allruns, host_pick, mo, pl, show_flagged):
    if allruns.height:
        runs = allruns.filter((pl.col("status") == "ok") & (pl.col("host_hash") == host_pick.value))
        _flagged = runs.filter(pl.col("flags").fill_null("") != "") if "flags" in runs.columns else runs.head(0)
        if not show_flagged.value and "flags" in runs.columns:
            runs = runs.filter(pl.col("flags").fill_null("") == "")
        ring = runs.filter(pl.col("test") == "ring")
        if "medium" not in ring.columns:  # c2c-only results: an empty frame with the ring columns
            ring = runs.head(0).with_columns(
                [pl.lit(None, dtype=pl.Utf8).alias(c) for c in ["medium", "flags"] if c not in runs.columns]
                + [pl.lit(None, dtype=pl.Int64).alias(c) for c in ["writers", "readers", "msg_size", "window",
                                                                   "window_bytes"] if c not in runs.columns]
                + [pl.lit(None, dtype=pl.Float64).alias(c) for c in [
                    "e2e_p50", "e2e_p99", "e2e_mean", "transit_p50", "transit_p99", "transit_mean", "wait_mean",
                    "lag_mean", "tx_msgs_per_s", "rx_msgs_per_s"] if c not in runs.columns])
        c2c = runs.filter(pl.col("test") == "c2c")
        _n_hosts = allruns["host_hash"].n_unique()
        _warn = []
        if _n_hosts > 1:
            _warn.append(f"results hold {_n_hosts} hosts; showing `{host_pick.value}` only")
        if _flagged.height:
            _f = _flagged.group_by("flags").len().sort("len", descending=True)
            _warn.append(f"{_flagged.height} flagged run(s): " + ", ".join(
                f"{r['flags']} x{r['len']}" for r in _f.iter_rows(named=True)))
        _out = mo.callout(mo.md("<br>".join(_warn)), kind="warn") if _warn else mo.md("")
    else:
        runs = ring = c2c = allruns
        _out = mo.md("no results")
    _out
    return c2c, ring


@app.cell
def _(PLACE_COLORS, c2c, go, mo, ns_label, pl, ring, size_label):
    # 1. latency vs message size, with the c2c floor
    metric1 = mo.ui.dropdown(options=["transit_p50", "e2e_p50", "e2e_p99", "transit_p99"], value="transit_p50",
                             label="metric")
    win1 = mo.ui.radio(options=["default window", "window 64k"], value="window 64k", label="ring group")
    mo.hstack([metric1, win1], justify="start")
    return metric1, win1


@app.cell
def _(PLACE_COLORS, c2c, go, metric1, mo, ns_label, pl, ring, size_label, win1):
    _r = ring.filter((pl.col("medium") == "shm") & (pl.col("writers") == 1) & (pl.col("readers") == 1)) if ring.height \
        else ring
    if "window" in _r.columns and _r.height:
        _r = _r.filter(pl.col("window").is_null() if win1.value == "default window" else pl.col("window") == 65536)
    _r = _r.filter(pl.col("group").str.starts_with("size")) if _r.height else _r
    _fig = go.Figure()
    for _p in ["same_l3", "cross_l3", "smt_sibling"]:
        _d = _r.filter(pl.col("placement") == _p).group_by("msg_size").agg(pl.col(metric1.value).median()).sort(
            "msg_size") if _r.height else _r
        if _d.height:
            _fig.add_trace(go.Scatter(x=_d["msg_size"], y=_d[metric1.value], mode="lines+markers",
                                      name=f"ring {_p}", line=dict(color=PLACE_COLORS[_p])))
        _c = c2c.filter((pl.col("placement") == _p) & pl.col("lines").is_not_null())
        if _c.height and "one_way_p50_ns" in _c.columns:
            _c = _c.with_columns((pl.col("lines") * 64).alias("bytes")).group_by("bytes").agg(
                pl.col("one_way_p50_ns").median()).sort("bytes")
            _fig.add_trace(go.Scatter(x=_c["bytes"], y=_c["one_way_p50_ns"], mode="lines", name=f"c2c floor {_p}",
                                      line=dict(color=PLACE_COLORS[_p], dash="dot")))
    _ticks = [64 << i for i in range(11)]
    _fig.update_layout(
        title=f"1. {metric1.value} vs message size (shm 1x1); dotted = c2c one-way p50 for the same bytes",
        xaxis=dict(type="log", title="msg_size (bytes)", tickvals=_ticks, ticktext=[size_label(t) for t in _ticks]),
        yaxis=dict(type="log", title="ns"), height=480)
    _fig if _r.height or c2c.height else mo.md("1. no ring-latency / c2c results for this host")
    return


@app.cell
def _(go, mo, pl, ring):
    # 2. ring design: framing x slot_align x commit x fill
    _r = ring.filter(pl.col("suite") == "ring-design")
    if _r.height:
        _cols = [c for c in ["framing", "slot_align", "commit", "batch", "fill", "read_mode", "cursor_every", "pad_lines"]
                 if c in _r.columns]
        _r = _r.with_columns(pl.concat_str([pl.col(c).cast(pl.Utf8).fill_null("-") for c in _cols], separator=" ")
                             .alias("cfg"))
        _g = _r.group_by(["group", "cfg"]).agg(pl.col("transit_p50").median(), pl.col("transit_p99").median(),
                                                pl.col("rx_msgs_per_s").median()).sort(["group", "transit_p50"])
        _fig = go.Figure()
        _x = [f"{g}: {c}" for g, c in zip(_g["group"], _g["cfg"], strict=True)]
        _fig.add_trace(go.Bar(x=_x, y=_g["transit_p50"], name="transit p50"))
        _fig.add_trace(go.Bar(x=_x, y=_g["transit_p99"], name="transit p99"))
        _fig.update_layout(barmode="group", height=560, yaxis=dict(type="log", title="ns"),
                           title="2. ring design (" + " ".join(_cols) + "): transit p50 / p99",
                           xaxis=dict(tickangle=-45))
        _out = _fig
    else:
        _out = mo.md("2. no ring-design results")
    _out
    return


@app.cell
def _(make_subplots, go, mo, pl, ring, size_label):
    # 3. saturation: window on x
    _r = ring.filter(pl.col("suite") == "ring-saturation")
    if _r.height and "window_bytes" in _r.columns:
        _fig = make_subplots(rows=1, cols=2, subplot_titles=["e2e p50 / p99", "messages / s"])
        for _i, ((_m, _s), _d) in enumerate(_r.group_by(["medium", "msg_size"], maintain_order=True)):
            _d = _d.group_by("window_bytes").agg(pl.col("e2e_p50").median(), pl.col("e2e_p99").median(),
                                                 pl.col("rx_msgs_per_s").median()).sort("window_bytes")
            _n = f"{_m} {size_label(_s)}"
            _fig.add_trace(go.Scatter(x=_d["window_bytes"], y=_d["e2e_p50"], name=f"{_n} p50", legendgroup=_n),
                           row=1, col=1)
            _fig.add_trace(go.Scatter(x=_d["window_bytes"], y=_d["e2e_p99"], name=f"{_n} p99", legendgroup=_n,
                                      line=dict(dash="dot")), row=1, col=1)
            _fig.add_trace(go.Scatter(x=_d["window_bytes"], y=_d["rx_msgs_per_s"], name=_n, legendgroup=_n,
                                      showlegend=False), row=1, col=2)
        _fig.update_xaxes(type="log", title="window (bytes)")
        _fig.update_yaxes(type="log", title="ns", row=1, col=1)
        _fig.update_yaxes(type="log", title="msgs/s", row=1, col=2)
        _fig.update_layout(height=480, title="3. saturation: at rate max e2e grows with the window (queueing)")
        _out = _fig
    else:
        _out = mo.md("3. no ring-saturation results")
    _out
    return


@app.cell
def _(go, mo, pl, ring, size_label):
    # 4. where the time goes
    _r = ring.filter(pl.col("lag_mean").is_not_null()) if ring.height else ring
    if _r.height:
        _r = _r.with_columns(pl.concat_str([pl.col("suite"), pl.col("medium"),
                                            pl.col("writers").cast(pl.Utf8) + "x" + pl.col("readers").cast(pl.Utf8),
                                            pl.col("msg_size").map_elements(size_label, return_dtype=pl.Utf8),
                                            pl.col("placement")], separator=" ").alias("label"))
        _g = _r.group_by("label").agg(pl.col("lag_mean").median(), pl.col("wait_mean").median(),
                                      pl.col("transit_mean").median(), pl.col("e2e_mean").median()).sort("e2e_mean")
        _fig = go.Figure()
        for _c, _col in [("lag_mean", "#bab0ac"), ("wait_mean", "#f28e2b"), ("transit_mean", "#4e79a7")]:
            _fig.add_trace(go.Bar(y=_g["label"], x=_g[_c], name=_c.replace("_mean", ""), orientation="h",
                                  marker_color=_col))
        _fig.update_layout(barmode="stack", height=max(400, 18 * _g.height), xaxis=dict(type="log", title="ns (mean)"),
                           title="4. where the time goes: e2e = lag + wait + transit (means)")
        _out = _fig
    else:
        _out = mo.md("4. no ring results")
    _out
    return


@app.cell
def _(MEDIA_COLORS, make_subplots, go, mo, pl, ring):
    # 5. fan-out
    _r = ring.filter((pl.col("suite") == "fan-out") & (pl.col("writers") == 1)) if ring.height else ring
    if _r.height:
        _fig = make_subplots(rows=1, cols=2, subplot_titles=["writer msgs/s", "reader e2e / transit p99"])
        for (_m, _p), _d in _r.group_by(["medium", "placement"], maintain_order=True):
            _d = _d.group_by("readers").agg(pl.col("tx_msgs_per_s").median(), pl.col("e2e_p99").median(),
                                            pl.col("transit_p99").median()).sort("readers")
            _n = f"{_m} {_p}"
            _c = MEDIA_COLORS.get(_m)
            _fig.add_trace(go.Scatter(x=_d["readers"], y=_d["tx_msgs_per_s"], name=_n, legendgroup=_n,
                                      line=dict(color=_c)), row=1, col=1)
            _fig.add_trace(go.Scatter(x=_d["readers"], y=_d["transit_p99"], name=f"{_n} transit", legendgroup=_n,
                                      line=dict(color=_c, dash="dot"), showlegend=False), row=1, col=2)
            _fig.add_trace(go.Scatter(x=_d["readers"], y=_d["e2e_p99"], name=f"{_n} e2e", legendgroup=_n,
                                      line=dict(color=_c), showlegend=False), row=1, col=2)
        _fig.update_xaxes(title="readers")
        _fig.update_yaxes(type="log")
        _fig.update_layout(height=460, title="5. fan-out: one writer, N readers (block: the slowest reader sets the pace)")
        _out = _fig
    else:
        _out = mo.md("5. no fan-out results")
    _out
    return


@app.cell
def _(MEDIA_COLORS, go, mo, ns_label, pl, ring, size_label):
    # 6. media at equal window
    _r = ring.filter(pl.col("suite") == "fair")
    if _r.height:
        _g = _r.group_by(["medium", "msg_size"]).agg(pl.col("transit_p50").median(), pl.col("transit_p99").median(),
                                                     pl.col("e2e_p99").median(),
                                                     pl.col("rx_msgs_per_s").median()).sort(["msg_size", "medium"])
        _fig = go.Figure()
        for _m in _g["medium"].unique().sort():
            _d = _g.filter(pl.col("medium") == _m)
            _fig.add_trace(go.Bar(x=[size_label(s) for s in _d["msg_size"]], y=_d["transit_p50"], name=f"{_m}",
                                  marker_color=MEDIA_COLORS.get(_m),
                                  error_y=dict(type="data", symmetric=False,
                                               array=(_d["transit_p99"] - _d["transit_p50"]).to_list()),
                                  hovertext=[f"p99 {ns_label(a)}, {b / 1e6:.2f} M msg/s"
                                             for a, b in zip(_d["transit_p99"], _d["rx_msgs_per_s"], strict=True)]))
        _fig.update_layout(barmode="group", height=460, yaxis=dict(type="log", title="transit ns"),
                           xaxis=dict(title="msg_size"),
                           title="6. media at equal window: transit p50 (bar) to p99 (whisker)")
        _out = _fig
    else:
        _out = mo.md("6. no fair results (Aeron / uws must be built into ct-core)")
    _out
    return


@app.cell
def _(mo, pl, ring, size_label):
    _opts = {}
    for _r in ring.sort("run_id").iter_rows(named=True):
        _opts[f"{_r['suite']}/{_r['run_id']} {_r['medium']} {_r['writers']}x{_r['readers']} "
              f"{size_label(_r['msg_size'])} {_r['placement']}"] = f"{_r['suite']}/{_r['run_id']}"
    run_pick = mo.ui.dropdown(options=_opts or {"(none)": ""}, value=next(iter(_opts), "(none)"), label="run",
                              searchable=True)
    run_pick
    return (run_pick,)


@app.cell
def _(RESULTS, make_subplots, go, mo, pl, run_pick):
    # 7. one run over time
    _p = RESULTS / run_pick.value / "timeseries.csv" if run_pick.value else None
    if _p is not None and _p.exists():
        _ts = pl.read_csv(_p, infer_schema_length=None)
        _fig = make_subplots(rows=2, cols=1, shared_xaxes=True, subplot_titles=["messages / s", "e2e per interval"])
        _t0 = _ts["t_ns"].min()
        _ts = _ts.with_columns(((pl.col("t_ns") - _t0) / 1e9).alias("t_s"))
        for (_role, _id), _d in _ts.group_by(["role", "id"], maintain_order=True):
            # msgs per interval -> rate over the interval since the previous row
            _d = _d.sort("t_s")
            _dt = _d["t_s"].diff()
            _d = _d.with_columns((pl.col("msgs") / _dt.fill_null(_dt.median() or 0.1)).alias("msgs_per_s"))
            _fig.add_trace(go.Scatter(x=_d["t_s"], y=_d["msgs_per_s"], name=f"{_role}{_id}"), row=1, col=1)
            if _role == "reader":
                for _q, _dash in [("e2e_p50", None), ("e2e_p99", "dot"), ("e2e_max", "dash")]:
                    if _q in _d.columns:
                        _fig.add_trace(go.Scatter(x=_d["t_s"], y=_d[_q], name=f"reader{_id} {_q}",
                                                  line=dict(dash=_dash)), row=2, col=1)
        if "phase" in _ts.columns:
            _w = _ts.filter(pl.col("phase") == "warmup")
            if _w.height:
                _fig.add_vrect(x0=_w["t_s"].min(), x1=_w["t_s"].max(), fillcolor="#bab0ac", opacity=0.25,
                               line_width=0, annotation_text="warmup")
        _fig.update_yaxes(type="log", row=2, col=1, title="ns")
        _fig.update_xaxes(title="s", row=2, col=1)
        _fig.update_layout(height=620, title=f"7. {run_pick.value} over time")
        _out = _fig
    else:
        _out = mo.md("7. pick a run")
    _out
    return


@app.cell
def _(RESULTS, go, host_pick, mo, pl):
    # 8. c2c matrix
    _mats = sorted(RESULTS.glob("*/r*/matrix.csv"))
    _mats = [m for m in _mats if (m.parent / "run.json").exists() and host_pick.value in (m.parent / "run.json").read_text()]
    if _mats:
        _m = pl.read_csv(_mats[-1])
        _cpus = sorted(set(_m["cpu_a"].to_list()) | set(_m["cpu_b"].to_list()))
        _ix = {c: i for i, c in enumerate(_cpus)}
        _z = [[None] * len(_cpus) for _ in _cpus]
        _col = "one_way_p50_ns" if "one_way_p50_ns" in _m.columns else _m.columns[-1]
        for _r in _m.iter_rows(named=True):
            _z[_ix[_r["cpu_a"]]][_ix[_r["cpu_b"]]] = _r[_col]
        _fig = go.Figure(go.Heatmap(z=_z, x=[str(c) for c in _cpus], y=[str(c) for c in _cpus], colorscale="Viridis",
                                    colorbar=dict(title="ns")))
        _fig.update_layout(height=640, width=720, title=f"8. c2c one-way p50, 1 line ({_mats[-1].parent.name})",
                           xaxis=dict(title="cpu_b"), yaxis=dict(title="cpu_a", autorange="reversed"))
        _out = _fig
    else:
        _out = mo.md("8. no c2c matrix for this host")
    _out
    return


if __name__ == "__main__":
    app.run()
