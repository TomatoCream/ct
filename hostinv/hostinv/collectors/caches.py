"""caches: per level of cpu0 (and of the first CPU of other L3 groups when they differ)."""

from ..sources import Sources, parse_cpulist, parse_size, unavailable

SECTION = "caches"
CATEGORY = "hardware"
SYS = "/sys/devices/system/cpu"


def of_cpu(src: Sources, c: int) -> list[dict]:
    out = []
    for idx in src.glob(f"{SYS}/cpu{c}/cache/index*"):
        e: dict = {}
        for f in ("level", "type", "size", "coherency_line_size", "ways_of_associativity", "number_of_sets"):
            v = src.read(f"{idx}/{f}")
            if v is None:
                e[f] = unavailable(src.why(f"{idx}/{f}"))
            elif f == "size":
                e["size_bytes"] = parse_size(v) or unavailable(f"bad size {v!r}")
            elif f == "type":
                e[f] = v
            else:
                e[f] = int(v) if v.isdigit() else v
        out.append(e)
    return out


def collect(src: Sources) -> dict:
    base = of_cpu(src, 0)
    if not base:
        return unavailable("no cache info under cpu0/cache")
    firsts = set()
    for idx in src.glob(f"{SYS}/cpu*/cache/index*"):
        if src.read(f"{idx}/level") == "3":
            sh = src.read(f"{idx}/shared_cpu_list")
            if sh:
                firsts.add(parse_cpulist(sh)[0])
    others = {str(c): of_cpu(src, c) for c in sorted(firsts) if c != 0}
    differ = {c: v for c, v in others.items() if v != base}
    return {"levels": base, "differs_by_l3_group": differ} if differ else {"levels": base}
