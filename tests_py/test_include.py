"""testsuite include: (011_mix_all.yaml) and the numbered file names."""

from pathlib import Path

import pytest

from ct.suite import SuiteError, expand, load_suite

REPO = Path(__file__).resolve().parents[1]


def _w(p: Path, text: str) -> Path:
    p.write_text(text)
    return p


def test_include_prefixes_groups_and_layers_defaults(tmp_path):
    _w(tmp_path / "a.yaml", """
name: a
defaults: { test: latency, hops: 1m }
groups:
  - name: g
    defaults: { repeats: 2 }
    matrix: { buffer_size: [4k, 8k] }
""")
    top = _w(tmp_path / "top.yaml", """
name: top
defaults: { pages: thp, hops: 2m }
include: [a.yaml]
""")
    s, _ = load_suite(top)
    assert [g.name for g in s.groups] == ["a/g"]
    runs = expand(s)
    assert len(runs) == 2
    p = runs[0].params
    assert p["hops"] == 1 << 20  # included file's defaults beat the including file's
    assert p["pages"] == "thp"   # the including file's defaults still apply
    assert p["repeats"] == 2


def test_include_cycle_and_missing(tmp_path):
    _w(tmp_path / "a.yaml", "name: a\ninclude: [b.yaml]\n")
    _w(tmp_path / "b.yaml", "name: b\ninclude: [a.yaml]\n")
    with pytest.raises(SuiteError, match="cycle"):
        load_suite(tmp_path / "a.yaml")
    _w(tmp_path / "c.yaml", "name: c\ninclude: [nope.yaml]\n")
    with pytest.raises(SuiteError, match="no such file"):
        load_suite(tmp_path / "c.yaml")


def test_all_yaml_is_the_union_of_its_suites():
    s, _ = load_suite(REPO / "testsuites/011_mix_all.yaml")
    union = set()
    import yaml

    for inc in yaml.safe_load((REPO / "testsuites/011_mix_all.yaml").read_text())["include"]:
        union |= {r.hash for r in expand(load_suite(REPO / "testsuites" / inc)[0])}
    assert {r.hash for r in expand(s)} == union


def test_suite_files_are_numbered_with_shape_and_name():
    """testsuites/NNN_<writers>x<readers>_<name>.yaml (or mix), numbers 000.. without gaps, the
    suite's name: last (results go to results/<name>)."""
    import re

    files = sorted((REPO / "testsuites").glob("*.yaml"))
    for i, f in enumerate(files):
        m = re.fullmatch(r"(\d{3})_(\d+|N|M)x(\d+|N)_(.+)|(\d{3})_mix_(.+)", f.stem)
        assert m, f"{f.name}: want NNN_<W>x<R>_<name>.yaml or NNN_mix_<name>.yaml"
        num, name = (m[1], m[4]) if m[1] else (m[5], m[6])
        assert int(num) == i, f"{f.name}: number {num}, expected {i:03d} (no gaps)"
        s, _ = load_suite(f)
        assert s.name == name, f"{f.name}: name: {s.name!r} should be {name!r}"


def test_every_suite_and_group_has_description_under_name():
    """Shipped suites: `description:` is the line right after the suite's `name:` and after every
    group's `- name:`."""
    for f in sorted((REPO / "testsuites").glob("*.yaml")):
        lines = [ln for ln in f.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
        for i, ln in enumerate(lines):
            if ln.startswith("name:"):
                assert lines[i + 1].startswith("description:"), f"{f.name}: suite description under name:"
            elif ln.startswith("  - name:"):
                assert lines[i + 1].startswith("    description:"), f"{f.name}: {ln.strip()}: description under it"
        s, _ = load_suite(f)
        assert s.description and all(g.description for g in s.groups), f.name
