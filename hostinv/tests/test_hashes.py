import json

import hostinv


def collect(root):
    return hostinv.collect(src=hostinv.Sources(root))


def test_same_fixture_same_hashes():
    from conftest import FIX

    assert collect(FIX / "amd-laptop").hashes == collect(FIX / "amd-laptop").hashes


def test_volatile_changes_no_hash(fixture_copy):
    root = fixture_copy("intel-desktop")
    before = collect(root).hashes
    (root / "proc/uptime").write_text("99999.0 1.0\n")
    (root / "sys/class/hwmon/hwmon0/temp1_input").write_text("90000\n")
    (root / "proc/loadavg").write_text("5.0 5.0 5.0 1/1 1\n")
    c = (root / "cmd/chronyc_-c_tracking.txt").read_text().split(",")
    c[4] = "0.123"  # offset
    (root / "cmd/chronyc_-c_tracking.txt").write_text(",".join(c))
    assert collect(root).hashes == before


def test_vm_link_state_and_address_no_hash(fixture_copy):
    root = fixture_copy("vm")
    before = collect(root).hashes
    links = json.loads((root / "cmd/ip_-j_-d_link.txt").read_text())
    links[1]["operstate"] = "DOWN"
    (root / "cmd/ip_-j_-d_link.txt").write_text(json.dumps(links))
    addrs = json.loads((root / "cmd/ip_-j_addr.txt").read_text())
    addrs[0]["addr_info"][0]["local"] = "10.9.9.9"
    (root / "cmd/ip_-j_addr.txt").write_text(json.dumps(addrs))
    assert collect(root).hashes == before


def test_governor_changes_only_settings(fixture_copy):
    root = fixture_copy("intel-desktop")
    a = collect(root).hashes
    for p in root.glob("sys/devices/system/cpu/cpufreq/policy*/scaling_governor"):
        p.write_text("performance\n")
    b = collect(root).hashes
    assert {k for k in a if a[k] != b[k]} == {"settings", "all"}


def test_registered_software_changes_only_software(inv):
    from conftest import FIX

    version = {"v": "1.0"}
    hostinv.register("my-bench", lambda: {"version": version["v"]})
    try:
        a = collect(FIX / "vm").hashes
        version["v"] = "1.1"
        b = collect(FIX / "vm").hashes
    finally:
        hostinv.unregister("my-bench")
    assert {k for k in a if a[k] != b[k]} == {"software", "all"}


def test_hardware_differs_between_machines(inv):
    a, b = inv("amd-laptop").hashes, inv("intel-desktop").hashes
    assert a["hardware"] != b["hardware"]
