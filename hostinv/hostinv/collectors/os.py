"""os: release, kernel + config subset, NixOS system, glibc + tunables, uptime."""

import gzip
import os
import re

from ..sources import Sources, unavailable

SECTION = "os"
CATEGORY = "platform"
RULES = [("uptime_s", "volatile"), ("cmdline", "settings"), ("cmdline_params", "settings"),
         ("glibc.GLIBC_TUNABLES", "settings")]
KCONFIG = re.compile(r"^(CONFIG_HZ\w*|CONFIG_PREEMPT\w*|CONFIG_NO_HZ\w*|CONFIG_TRANSPARENT_HUGEPAGE\w*|"
                     r"CONFIG_HUGETLBFS|CONFIG_SCHED_\w+|CONFIG_X86_AMD_PSTATE\w*)=(.*)$")


def parse_cmdline(s: str) -> dict:
    out: dict = {}
    for tok in s.split():
        k, _, v = tok.partition("=")
        if k in out:  # repeated keys (hugepagesz=2M hugepagesz=1G): keep all
            out[k] = (out[k] if isinstance(out[k], list) else [out[k]]) + [v or True]
        else:
            out[k] = v if v else True
    return out


def kernel_config(src: Sources) -> dict:
    raw = src.read_bytes("/proc/config.gz")
    text = None
    if raw is not None:
        try:
            text = gzip.decompress(raw).decode(errors="replace")
        except OSError:
            text = None
    if text is None:
        rel = src.fact("uname", lambda: dict(zip(("sysname", "nodename", "release", "version", "machine"),
                                                os.uname(), strict=False)))
        r = rel.get("release") if isinstance(rel, dict) else None
        text = src.read(f"/boot/config-{r}") if r else None
    if text is None:
        return unavailable("no /proc/config.gz or /boot/config-<release>")
    out = {}
    for line in text.splitlines():
        m = KCONFIG.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def glibc(src: Sources) -> dict:
    out: dict = {"version": src.fact("libc", lambda: os.confstr("CS_GNU_LIBC_VERSION"))}
    ld = None
    ldd, why = src.run(["ldd", "/bin/sh"], keep_raw=False)
    if ldd:
        m = re.search(r"(/\S*ld-linux[\w.-]*\.so[\w.]*)", ldd)
        ld = m.group(1) if m else None
    if ld is None and src.exists("/lib64/ld-linux-x86-64.so.2"):
        ld = "/lib64/ld-linux-x86-64.so.2"
    if ld:
        tun, why = src.run([ld, "--list-tunables"])
        if tun:
            t = {}
            for line in tun.splitlines():
                m = re.match(r"^(glibc\.\S+):\s*(\S+)", line)
                if m:
                    t[m.group(1)] = m.group(2)
            out["tunables"] = t
        else:
            out["tunables"] = unavailable(why)
    else:
        out["tunables"] = unavailable("dynamic loader not found (ldd)")
    out["GLIBC_TUNABLES"] = src.fact("env_GLIBC_TUNABLES", lambda: os.environ.get("GLIBC_TUNABLES", ""))
    return out


def collect(src: Sources) -> dict:
    d: dict = {}
    rel = src.read("/etc/os-release")
    if rel is None:
        d["release"] = unavailable(src.why("/etc/os-release"))
    else:
        kv = {}
        for line in rel.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k] = v.strip().strip('"')
        d["release"] = {k: kv.get(k, unavailable(f"no {k} in os-release")) for k in ("ID", "VERSION_ID", "PRETTY_NAME")}
    un = src.fact("uname", lambda: dict(zip(("sysname", "nodename", "release", "version", "machine"), os.uname(),
                                             strict=False)))
    if isinstance(un, dict) and "release" in un:
        d["kernel_release"], d["kernel_build"], d["machine"] = un["release"], un["version"], un["machine"]
    else:
        d["kernel_release"] = un
    cmd = src.get("/proc/cmdline")
    d["cmdline"] = cmd
    d["cmdline_params"] = parse_cmdline(cmd) if isinstance(cmd, str) else cmd
    d["kernel_config"] = kernel_config(src)
    if src.exists("/run/current-system"):
        d["nixos"] = {"system": src.readlink("/run/current-system") or unavailable("not a link")}
        v, why = src.run(["nixos-version"])
        d["nixos"]["version"] = v.strip() if v else unavailable(why)
    d["glibc"] = glibc(src)
    up = src.read("/proc/uptime")
    d["uptime_s"] = float(up.split()[0]) if up else unavailable(src.why("/proc/uptime"))
    return d
