import hostinv


def test_intel_no_turbo_inverted(inv):
    assert inv("intel-desktop").sections["frequency"]["boost"] is False


def test_amd_boost_on(inv):
    assert inv("amd-laptop").sections["frequency"]["boost"] is True


def test_policy_boost(tmp_path):
    for i, v in enumerate(("0", "1")):
        p = tmp_path / f"sys/devices/system/cpu/cpufreq/policy{i}"
        p.mkdir(parents=True)
        (p / "boost").write_text(v)
    from hostinv.collectors.frequency import boost

    assert boost(hostinv.Sources(tmp_path)) is True


def test_mixed_governors_collapse(inv, fixture_copy):
    root = fixture_copy("intel-desktop")
    (root / "sys/devices/system/cpu/cpufreq/policy3/scaling_governor").write_text("performance\n")
    f = hostinv.collect(src=hostinv.Sources(root)).sections["frequency"]
    assert isinstance(f["governor"], dict) and f["governor"]["policy3"] == "performance"
    assert f["driver"] == "intel_pstate"  # all agree: one value
