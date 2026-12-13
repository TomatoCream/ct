import textwrap

import pytest

from ct.suite import SuiteError, expand, load_suite, params_hash, parse_size


def write(tmp_path, text):
    p = tmp_path / "s.yaml"
    p.write_text(textwrap.dedent(text))
    return p


BASE = """
name: t
defaults: {test: write, region_size: 64m, passes: 1}
groups:
  - name: g
    matrix:
      method: [memset, avx512_nt]
      msg_size: [64, 4k]
"""


def test_sizes():
    assert parse_size(64) == 64
    assert parse_size("4k") == 4096
    assert parse_size("64k") == 65536
    assert parse_size("1g") == 1 << 30
    assert parse_size("64m") == 64 << 20
    with pytest.raises(ValueError):
        parse_size("4q")


def test_unknown_key_has_line_and_nearest(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults:
          region_size: 64m
          pasess: 2
        groups:
          - name: g
            matrix: {method: [memset], msg_size: [64]}
        """)
    with pytest.raises(SuiteError) as e:
        load_suite(p)
    msg = str(e.value)
    assert f"{p}:4:" in msg
    assert "'passes'" in msg


def test_unknown_matrix_key(tmp_path):
    p = write(tmp_path, """\
        name: t
        groups:
          - name: g
            matrix:
              methd: [memset]
              msg_size: [64]
        """)
    with pytest.raises(SuiteError) as e:
        load_suite(p)
    assert "did you mean 'method'" in str(e.value)
    assert f"{p}:" in str(e.value)


def test_bad_value(tmp_path):
    p = write(tmp_path, """\
        name: t
        groups:
          - name: g
            matrix: {method: [memset], msg_size: [64], pages: [8k]}
        """)
    with pytest.raises(SuiteError):
        load_suite(p)


def test_expansion_and_precedence(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults: {test: write, passes: 2, repeats: 2}
        groups:
          - name: g
            defaults: {passes: 3}
            matrix: {method: [memset], msg_size: [64, 4k], repeats: [5]}
        """)
    suite, _ = load_suite(p)
    runs = expand(suite)
    assert len(runs) == 2
    r = runs[0].params
    assert r["passes"] == 3  # group defaults beat file defaults
    assert r["repeats"] == 5  # matrix beats group defaults
    assert r["region_size"] == 128 << 20  # built-in default
    assert r["msg_size"] == 64 and runs[1].params["msg_size"] == 4096


def test_dropped_keys_and_duplicates(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults: {test: write}
        groups:
          - name: a
            matrix: {method: [memset, avx512_nt], msg_size: [64], fence: [per_block, end]}
          - name: b
            matrix: {method: [memset], msg_size: [64]}
        """)
    runs = expand(load_suite(p)[0])
    # memset x 2 fences collapse into one (fence dropped), plus avx512_nt x 2; group b duplicates memset
    assert len(runs) == 3
    memset = [r for r in runs if r.params["method"] == "memset"]
    assert len(memset) == 1 and "fence" not in memset[0].params
    assert memset[0].groups == ["a", "b"]


def test_pattern_implied_by_method(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults: {test: write}
        groups:
          - name: g
            matrix: {method: [avx512_nt_copy, memset, pwrite], msg_size: [64]}
        """)
    runs = {r.params["method"]: r.params for r in expand(load_suite(p)[0])}
    assert runs["avx512_nt_copy"]["pattern"] == "stage"
    assert runs["memset"]["pattern"] == "fill"
    assert runs["pwrite"]["pattern"] == "fill"  # pwrite keeps the given pattern


def test_stable_ids(tmp_path):
    p = write(tmp_path, BASE)
    a = [r.id for r in expand(load_suite(p)[0])]
    b = [r.id for r in expand(load_suite(p)[0])]
    assert a == b
    assert all(len(x) == len("r0000-abcdef") and x.startswith("r") for x in a)
    assert params_hash({"a": 1, "b": 2}) == params_hash({"b": 2, "a": 1})


def test_shipped_suites_validate():
    from tests_py.conftest import ROOT

    for name in ("000_mix_smoke.yaml", "003_1x0_write-128m.yaml", "001_0x1_latency.yaml"):
        suite, _ = load_suite(ROOT / "testsuites" / name)
        assert expand(suite)


def test_kinds_keep_their_own_keys(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults: {region_size: 64m, hops: 1m, repeats: 1}
        groups:
          - name: w
            defaults: {test: write}
            matrix: {method: [memset], msg_size: [64]}
          - name: l
            defaults: {test: latency}
            matrix: {buffer_size: [4k, 1.5m]}
        """)
    runs = expand(load_suite(p)[0])
    w = [r for r in runs if r.test == "write"]
    lat = [r for r in runs if r.test == "latency"]
    assert len(w) == 1 and len(lat) == 2
    assert "hops" not in w[0].params and w[0].params["region_size"] == 64 << 20
    assert "region_size" not in lat[0].params and "method" not in lat[0].params
    assert lat[1].params["buffer_size"] == 3 << 19
    assert lat[0].params["hops"] == 1 << 20 and lat[0].params["pages"] == "thp"  # kind default


def test_missing_test_and_required(tmp_path):
    p = write(tmp_path, """\
        name: t
        groups:
          - name: g
            matrix: {method: [memset], msg_size: [64]}
        """)
    with pytest.raises(SuiteError) as e:
        expand(load_suite(p)[0])
    assert "no test" in str(e.value)
    p = write(tmp_path, """\
        name: t
        defaults: {test: latency}
        groups:
          - name: g
            matrix: {hops: [1m]}
        """)
    with pytest.raises(SuiteError) as e:
        expand(load_suite(p)[0])
    assert "buffer_size" in str(e.value)


def test_unknown_test(tmp_path):
    p = write(tmp_path, """\
        name: t
        defaults: {test: bandwidth}
        groups:
          - name: g
            matrix: {buffer_size: [4k]}
        """)
    with pytest.raises(SuiteError):
        load_suite(p)
