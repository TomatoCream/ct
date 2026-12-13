import json
import re

import hostinv
from hostinv import redact

MAC_FULL = re.compile(r"\b([0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.I)


def test_text_rules():
    s = "link/ether 02:11:22:33:44:55 brd ff:ff:ff:ff:ff:ff\ninet 10.1.2.3/24\ninet6 2a05:d018:1:2:3:4:5:6/128\n" \
        "inet6 fe80::1/64\nSerial Number: ABC123\nUUID: 1234\n10:00:00 done 127.0.0.1 ::1 wlx3005054696dc"
    out = redact.text(s, ips=True)
    assert "02:11:22:xx:xx:xx" in out and not MAC_FULL.search(out)
    assert "10.1.2.3" not in out and "2a05:d018" not in out and "fe80::1" not in out
    assert "ABC123" not in out and "Serial Number: <redacted>" in out
    assert "10:00:00" in out and "127.0.0.1" in out and "::1" in out  # times and loopback kept
    assert "wlx300505xxxxxx" in out


def test_ips_kept_when_not_asked():
    assert "1.2.3.4" in redact.text("version 1.2.3.4")


def test_inventory_and_raw_clean(inv):
    i = inv("vm")
    js = hostinv.dumps(i)
    assert not MAC_FULL.search(js.replace("00:00:00:00:00:00", ""))
    assert "10.1.2.3" not in js and "2a05:d018" not in js
    raw = "".join(i._raw.values())
    assert "10.1.2.3" not in raw and "02:11:22:33:44:55" not in raw


def test_dimm_serial_absent(inv):
    i = inv("intel-desktop")
    js = hostinv.dumps(i)
    assert "Serial" not in js
    assert "Serial Number: <redacted>" in i._raw["dmidecode-memory.txt"]


def test_obj_drops_secret_keys():
    assert redact.obj({"serial": "x", "a": {"product_uuid": "y", "b": "aa:bb:cc:dd:ee:ff"}}) == \
        {"a": {"b": "aa:bb:cc:xx:xx:xx"}}


def test_save_writes_scrubbed(inv, tmp_path):
    i = inv("vm")
    p = hostinv.save(i, tmp_path)
    d = json.loads(p.read_text())
    assert d["schema"] == 1 and d["host"] == "vm"
    for f in (tmp_path / "vm.raw").glob("*"):
        assert "10.1.2.3" not in f.read_text()
