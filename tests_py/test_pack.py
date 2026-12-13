import gzip
import io
import json
import tarfile

from ct.pack import check_pack, pack


def suite(tmp_path):
    d = tmp_path / "results" / "demo"
    (d / "r0000-abcdef").mkdir(parents=True)
    (d / "testsuite.yaml").write_text("name: demo\n")
    (d / "runs.csv").write_text("run_id,status\nr0000-abcdef,ok\n")
    (d / "r0000-abcdef" / "status").write_text("ok\n")
    (d / "r0000-abcdef" / "run.json").write_text("{}")
    (d / "r0000-abcdef" / "blocks.csv.gz").write_bytes(gzip.compress(b"a,b\n1,2\n"))
    (d / "hosts").mkdir()
    (d / "hosts" / "box.json").write_text(json.dumps({"host": "box", "hashes": {"all": "f00"}, "checks": []}))
    return d


def names(path):
    with tarfile.open(path) as t:
        return {m.name.split("/", 1)[1] for m in t.getmembers()}


def test_pack_contents_and_manifest(tmp_path):
    path, meta = pack([suite(tmp_path)], tmp_path / "dist", with_source=False, name="p")
    n = names(path)
    assert {"README.org", "PACKAGE.json", "MANIFEST.sha256", "results/demo/runs.csv",
            "results/demo/hosts/box.json", "results/demo/r0000-abcdef/run.json"} <= n
    assert "results/demo/r0000-abcdef/blocks.csv.gz" not in n
    assert meta["left_out"] == {"blocks.csv.gz": 1}
    assert meta["suites"][0]["runs"] == {"ok": 1} and meta["suites"][0]["hosts"][0]["host"] == "box"
    assert check_pack(path) == (len(n) - 1, [])


def test_with_blocks_and_source(tmp_path):
    path, _ = pack([suite(tmp_path)], tmp_path / "dist", with_blocks=True, name="q")
    n = names(path)
    assert "results/demo/r0000-abcdef/blocks.csv.gz" in n
    assert "source/ct/pack.py" in n and "source/hostinv/hostinv/core.py" in n
    assert not any(x.startswith("source/results/") for x in n)


def test_check_pack_detects_tampering(tmp_path):
    path, _ = pack([suite(tmp_path)], tmp_path / "dist", with_source=False, name="r")
    bad = tmp_path / "bad.tar.xz"
    with tarfile.open(path) as src, tarfile.open(bad, "w:xz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            if m.name.endswith("runs.csv"):
                data = data.replace(b"ok", b"KO")
            m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    _, problems = check_pack(bad)
    assert problems == ["checksum differs: results/demo/runs.csv"]
