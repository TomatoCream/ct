"""Build the synthetic fixture trees (intel-desktop, vm, arm-min) and add a battery to amd-laptop.

amd-laptop itself is captured from a real machine: hostinv capture-fixture tests/fixtures/amd-laptop.
Run from hostinv/: python3 tests/make_fixtures.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent / "fixtures"


def write(root: Path, files: dict[str, str]) -> None:
    for p, text in files.items():
        f = root / p.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if text.endswith("\n") or text == "" else text + "\n")


def cpu_tree(n: int, smt: bool, l3_groups: list[list[int]], driver: str | None, governor: str = "performance",
             extra_policy: dict[str, str] | None = None) -> dict[str, str]:
    f: dict[str, str] = {}
    sysc = "/sys/devices/system/cpu"
    half = n // 2 if smt else n
    f[f"{sysc}/online"] = f"0-{n - 1}"
    f[f"{sysc}/possible"] = f"0-{n - 1}"
    f[f"{sysc}/present"] = f"0-{n - 1}"
    f[f"{sysc}/offline"] = ""
    f[f"{sysc}/smt/control"] = "on" if smt else "notsupported"
    f[f"{sysc}/smt/active"] = "1" if smt else "0"
    for c in range(n):
        core = c % half
        sib = f"{core},{core + half}" if smt else str(c)
        t = f"{sysc}/cpu{c}/topology"
        f[f"{t}/physical_package_id"] = "0"
        f[f"{t}/core_id"] = str(core)
        f[f"{t}/die_id"] = "0"
        f[f"{t}/thread_siblings_list"] = sib
        grp = next(g for g in l3_groups if c in g)
        caches = [(1, "Data", "48K", 12, 64), (1, "Instruction", "32K", 8, 64), (2, "Unified", "1280K", 10, 2048),
                  (3, "Unified", "30720K", 12, 40960)]
        for i, (lvl, typ, size, ways, sets) in enumerate(caches):
            ci = f"{sysc}/cpu{c}/cache/index{i}"
            f[f"{ci}/level"] = str(lvl)
            f[f"{ci}/type"] = typ
            f[f"{ci}/size"] = size
            f[f"{ci}/coherency_line_size"] = "64"
            f[f"{ci}/ways_of_associativity"] = str(ways)
            f[f"{ci}/number_of_sets"] = str(sets)
            shared = sib if lvl < 3 else ",".join(map(str, grp))
            f[f"{ci}/shared_cpu_list"] = shared
        if driver:
            p = f"{sysc}/cpufreq/policy{c}"
            f[f"{p}/scaling_driver"] = driver
            f[f"{p}/scaling_governor"] = governor
            f[f"{p}/scaling_min_freq"] = "800000"
            f[f"{p}/scaling_max_freq"] = "5000000"
            f[f"{p}/cpuinfo_min_freq"] = "800000"
            f[f"{p}/cpuinfo_max_freq"] = "5000000"
            f[f"{p}/scaling_cur_freq"] = "4200000"
            f[f"{p}/energy_performance_preference"] = "balance_performance"
            f[f"{sysc}/cpu{c}/cpufreq/scaling_cur_freq"] = "4200000"
            for k, v in (extra_policy or {}).items():
                f[f"{p}/{k}"] = v
    f["/sys/devices/system/node/node0/cpulist"] = f"0-{n - 1}"
    return f


def common(memtotal_kb: int, x86: bool = True) -> dict[str, str]:
    return {
        "/proc/meminfo": f"MemTotal:       {memtotal_kb} kB\nSwapTotal:             0 kB\nHugepagesize:       2048 kB",
        "/proc/loadavg": "0.10 0.20 0.30 1/400 12345",
        "/proc/uptime": "1000.00 30000.00",
        "/proc/self/cgroup": "0::/user.slice",
        "/sys/fs/cgroup/user.slice/cpu.max": "max 100000",
        "/sys/fs/cgroup/user.slice/memory.max": "max",
        "/sys/kernel/mm/transparent_hugepage/enabled": "always [madvise] never",
        "/sys/kernel/mm/transparent_hugepage/defrag": "always defer defer+madvise [madvise] never",
        "/sys/kernel/mm/transparent_hugepage/shmem_enabled": "always within_size [advise] never deny force",
        "/proc/sys/kernel/perf_event_paranoid": "2",
        "/proc/sys/vm/swappiness": "60",
        "/sys/devices/system/clocksource/clocksource0/current_clocksource": "tsc" if x86 else "arch_sys_counter",
        "/sys/devices/system/clocksource/clocksource0/available_clocksource": "tsc hpet acpi_pm" if x86 else "arch_sys_counter",
        "/etc/os-release": 'ID=debian\nVERSION_ID="13"\nPRETTY_NAME="Debian GNU/Linux 13 (trixie)"',
    }


def facts(name: str, ncpu: int, machine: str = "x86_64") -> dict:
    return {"hostname": name, "uname": {"sysname": "Linux", "nodename": name, "release": "6.12.0-1-amd64",
                                        "version": "#1 SMP PREEMPT_DYNAMIC Debian 6.12.0-1", "machine": machine},
            "affinity": list(range(ncpu)), "rlimit_memlock": 8388608, "rlimit_nofile": 1024, "gids": [1000],
            "libc": "glibc 2.41", "python": "3.13.1", "env_GLIBC_TUNABLES": ""}


def cpuinfo_x86(model: str, vendor: str, family: int, mdl: int, flags: str, microcode: str) -> str:
    return (f"processor\t: 0\nvendor_id\t: {vendor}\ncpu family\t: {family}\nmodel\t\t: {mdl}\nmodel name\t: {model}\n"
            f"stepping\t: 1\nmicrocode\t: {microcode}\nflags\t\t: {flags}\n")


def intel_desktop() -> None:
    root = HERE / "intel-desktop"
    shutil.rmtree(root, ignore_errors=True)
    n = 16
    f = cpu_tree(n, True, [list(range(n))], "intel_pstate", governor="powersave",
                 extra_policy={"base_frequency": "3600000"})
    f.update(common(32 * 1024 * 1024))
    f["/proc/cpuinfo"] = cpuinfo_x86("Intel(R) Core(TM) i7-12700K", "GenuineIntel", 6, 151,
                                     "fpu tsc constant_tsc nonstop_tsc rdtscp avx2 erms fsrm", "0x2c")
    f["/sys/devices/system/cpu/intel_pstate/status"] = "active"
    f["/sys/devices/system/cpu/intel_pstate/no_turbo"] = "1"  # boost OFF (inverted)
    f["/sys/devices/system/cpu/cpu0/thermal_throttle/core_throttle_count"] = "3"
    f["/sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages"] = "0"
    f["/sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages"] = "0"
    f["/proc/cmdline"] = "BOOT_IMAGE=/vmlinuz root=/dev/sda1 isolcpus=2-3 nohz_full=2-3 mitigations=auto"
    f["/proc/100/comm"] = "irqbalance"
    f["/sys/class/dmi/id/sys_vendor"] = "ASUS"
    f["/sys/class/dmi/id/product_name"] = "PRIME Z690"
    f["/sys/class/dmi/id/bios_version"] = "2004"
    f["/sys/devices/system/cpu/vulnerabilities/spectre_v2"] = "Mitigation: Enhanced IBRS"
    f["/sys/class/hwmon/hwmon0/name"] = "coretemp"
    f["/sys/class/hwmon/hwmon0/temp1_input"] = "45000"
    f["/sys/class/hwmon/hwmon0/temp1_label"] = "Package id 0"
    f["/cmd/systemd-detect-virt.txt"] = "none"
    f["/cmd/chronyc_-c_tracking.txt"] = ("A9FEA97B,169.254.169.123,3,1734000000.0,-0.000001234,0.000000100,"
                                         "0.000002000,-12.345,0.001,0.050,0.000100,0.000200,64.0,Normal")
    write(root, f)
    (root / "facts.json").write_text(json.dumps(facts("intel-desktop", n), indent=2) + "\n")
    write(root, {"/data/intel-desktop.dmidecode.txt": DMI})


DMI = """# hostinv: MemTotal_bytes=34359738368
# dmidecode 3.6

Handle 0x0040, DMI type 17, 92 bytes
Memory Device
\tTotal Width: 64 bits
\tData Width: 64 bits
\tSize: 16 GB
\tLocator: DIMM_A1
\tBank Locator: BANK 0
\tType: DDR5
\tSpeed: 4800 MT/s
\tManufacturer: Kingston
\tSerial Number: <redacted>
\tPart Number: KF548C38-16
\tRank: 1
\tConfigured Memory Speed: 4800 MT/s

Handle 0x0041, DMI type 17, 92 bytes
Memory Device
\tSize: No Module Installed
\tLocator: DIMM_A2

Handle 0x0042, DMI type 17, 92 bytes
Memory Device
\tData Width: 64 bits
\tSize: 16 GB
\tLocator: DIMM_B1
\tBank Locator: BANK 1
\tType: DDR5
\tSpeed: 4800 MT/s
\tManufacturer: Kingston
\tPart Number: KF548C38-16
\tRank: 1
\tConfigured Memory Speed: 4400 MT/s
"""


def vm() -> None:
    root = HERE / "vm"
    shutil.rmtree(root, ignore_errors=True)
    n = 4
    f = cpu_tree(n, False, [list(range(n))], None)
    f.update(common(8 * 1024 * 1024))
    f["/proc/cpuinfo"] = cpuinfo_x86("AMD EPYC 9R14", "AuthenticAMD", 25, 17,
                                     "fpu tsc rdtscp constant_tsc hypervisor avx2 erms", "0xffffffff")
    f["/sys/devices/system/clocksource/clocksource0/current_clocksource"] = "kvm-clock"
    f["/sys/devices/system/clocksource/clocksource0/available_clocksource"] = "kvm-clock tsc acpi_pm"
    f["/proc/cmdline"] = "console=ttyS0 root=/dev/vda1"
    f["/sys/fs/cgroup/user.slice/cpu.max"] = "200000 100000"
    f["/sys/fs/cgroup/user.slice/cpuset.cpus.effective"] = "0-1"
    f["/cmd/systemd-detect-virt.txt"] = "kvm"
    f["/cmd/ip_-j_-d_link.txt"] = json.dumps([
        {"ifname": "lo", "mtu": 65536, "operstate": "UNKNOWN"},
        {"ifname": "ens5", "mtu": 9001, "operstate": "UP", "address": "02:11:22:33:44:55"},
        {"ifname": "docker0", "mtu": 1500, "operstate": "DOWN", "linkinfo": {"info_kind": "bridge"}}])
    f["/cmd/ip_-j_addr.txt"] = json.dumps([
        {"ifname": "ens5", "addr_info": [{"family": "inet", "local": "10.1.2.3", "prefixlen": 24},
                                         {"family": "inet6", "local": "2a05:d018:1:2:3:4:5:6", "prefixlen": 128}]}])
    f["/sys/class/net/ens5/mtu"] = "9001"
    f["/sys/class/net/ens5/speed"] = "-1"
    f["/sys/class/net/ens5/duplex"] = "unknown"
    f["/sys/class/net/ens5/device.readlink"] = "../../../0000:00:05.0"
    f["/sys/class/net/ens5/device/current_link_speed"] = "Unknown"
    f["/sys/class/net/ens5/queues/rx-0/rps_cpus"] = "0"
    f["/sys/class/net/ens5/queues/tx-0/xps_cpus"] = "0"
    f["/proc/interrupts"] = "           CPU0       CPU1\n 24:  1000  2000  PCI-MSI 81920-edge  ens5-Tx-Rx-0"
    f["/proc/irq/24/smp_affinity_list"] = "0-3"
    f["/cmd/ethtool_-i_ens5.txt"] = "driver: ena\nversion: 6.12.0\nfirmware-version: \nbus-info: 0000:00:05.0"
    f["/cmd/ethtool_-g_ens5.txt"] = ("Ring parameters for ens5:\nPre-set maximums:\nRX:\t\t16384\nTX:\t\t1024\n"
                                     "Current hardware settings:\nRX:\t\t1024\nTX:\t\t1024")
    f["/cmd/ethtool_-k_ens5.txt"] = ("Features for ens5:\nrx-checksumming: on\ntx-checksumming: on\n"
                                     "generic-receive-offload: on\nlarge-receive-offload: off [fixed]")
    f["/cmd/ethtool_-c_ens5.txt"] = "#exit 1: netlink error: Operation not supported"
    f["/cmd/timedatectl_show.txt"] = "NTP=yes\nNTPSynchronized=yes"
    write(root, f)
    fa = facts("vm", n)
    fa["writable:/dev/hugepages"] = False
    (root / "facts.json").write_text(json.dumps(fa, indent=2) + "\n")
    write(root, {"/proc/self/mountinfo":
                 "30 25 0:27 / /dev/hugepages rw,relatime shared:13 - hugetlbfs hugetlbfs rw,pagesize=2M"})


def arm_min() -> None:
    root = HERE / "arm-min"
    shutil.rmtree(root, ignore_errors=True)
    f = {
        "/proc/cpuinfo": "processor\t: 0\nBogoMIPS\t: 108.00\nFeatures\t: fp asimd evtstrm crc32 cpuid\n"
                         "CPU implementer\t: 0x41\nCPU architecture: 8\nCPU part\t: 0xd0b\nCPU revision\t: 1\n",
        "/sys/devices/system/cpu/online": "0-3",
        "/proc/meminfo": "MemTotal:        4000000 kB",
        "/proc/cmdline": "console=ttyAMA0 root=/dev/mmcblk0p2",
    }
    for c in range(4):
        f[f"/sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list"] = str(c)
    write(root, f)
    (root / "facts.json").write_text(json.dumps(facts("arm-min", 4, machine="aarch64"), indent=2) + "\n")


def amd_battery() -> None:
    """The captured machine has no battery; add AC + BAT0 so on_ac / drift tests have a laptop."""
    root = HERE / "amd-laptop"
    write(root, {
        "/sys/class/power_supply/AC/type": "Mains",
        "/sys/class/power_supply/AC/online": "1",
        "/sys/class/power_supply/BAT0/type": "Battery",
        "/sys/class/power_supply/BAT0/status": "Full",
        "/sys/class/power_supply/hidpp_battery_0/type": "Battery",
        "/sys/class/power_supply/hidpp_battery_0/scope": "Device",
    })


if __name__ == "__main__":
    intel_desktop()
    vm()
    arm_min()
    amd_battery()
    print("fixtures written under", HERE)
