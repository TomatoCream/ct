import hostinv
from hostinv.collectors import register, unregister


def walk(o, path="$"):
    if o is None:
        yield path
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, f"{path}[{i}]")


def test_no_none_anywhere(inv):
    from conftest import MACHINES

    for m in MACHINES:
        d = inv(m).to_json()
        nones = list(walk({k: d[k] for k in ("sections", "state", "self_test", "hashes")}))
        assert nones == [], f"{m}: {nones[:5]}"


def test_removed_file_gives_reason(fixture_copy):
    root = fixture_copy("intel-desktop")
    (root / "sys/class/dmi/id/bios_version").unlink()
    ident = hostinv.collect(src=hostinv.Sources(root)).sections["identity"]
    assert ident["bios_version"] == {"unavailable": "missing: /sys/class/dmi/id/bios_version"}


def test_failing_command_gives_reason(fixture_copy):
    root = fixture_copy("amd-laptop")
    (root / "cmd/lscpu_-J.txt").write_text("#exit 1: lscpu: failed to determine number of CPUs\n")
    c = hostinv.collect(src=hostinv.Sources(root)).sections["cpu"]
    assert c["lscpu"]["unavailable"].startswith("lscpu exit 1")


def test_missing_command(inv):
    p = inv("arm-min").sections["power"]
    assert p["tuned"] == {"unavailable": "tuned-adm not installed"}


def test_collector_exception_isolated(inv):
    from conftest import FIX

    def boom(src):
        raise RuntimeError("broken probe")

    register("broken", boom)
    try:
        i = hostinv.collect(src=hostinv.Sources(FIX / "vm"))
    finally:
        unregister("broken")
    assert i.sections["broken"] == {"unavailable": "collector error: RuntimeError: broken probe"}
    assert "cpu" in i.sections and "unavailable" not in i.sections["cpu"]
