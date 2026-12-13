"""frequency: cpufreq policies (one value when all agree), boost (normalised), pstate, cpuidle."""

from ..sources import Sources, unavailable

SECTION = "frequency"
CATEGORY = "settings"
RULES = [("cpuinfo_min_khz", "hardware"), ("cpuinfo_max_khz", "hardware"), ("base_khz", "hardware"),
         ("amd_pstate_highest_perf", "hardware"), ("amd_pstate_prefcore_ranking", "hardware"),
         ("cpuidle.states", "platform")]
SYS = "/sys/devices/system/cpu"
FIELDS = {
    "driver": "scaling_driver",
    "governor": "scaling_governor",
    "epp": "energy_performance_preference",
    "scaling_min_khz": "scaling_min_freq",
    "scaling_max_khz": "scaling_max_freq",
    "cpuinfo_min_khz": "cpuinfo_min_freq",
    "cpuinfo_max_khz": "cpuinfo_max_freq",
    "amd_pstate_highest_perf": "amd_pstate_highest_perf",
    "amd_pstate_prefcore_ranking": "amd_pstate_prefcore_ranking",
}


def _val(v: str):
    return int(v) if v.isdigit() else v


def collapse(per: dict[str, object]) -> object:
    """One value when all policies agree, else {policyN: value}."""
    vals = list(per.values())
    if vals and all(v == vals[0] for v in vals):
        return vals[0]
    return per


def boost(src: Sources) -> object:
    """True / False, whatever the driver calls it."""
    v = src.read(f"{SYS}/cpufreq/boost")
    if v is not None:
        return v.strip() == "1"
    v = src.read(f"{SYS}/intel_pstate/no_turbo")
    if v is not None:
        return v.strip() == "0"  # inverted: no_turbo=1 means boost off
    per = [src.read(f"{p}/boost") for p in src.glob(f"{SYS}/cpufreq/policy*")]
    per = [p for p in per if p is not None]
    if per:
        return any(p.strip() == "1" for p in per)
    return unavailable("no cpufreq/boost, intel_pstate/no_turbo or policy*/boost")


def policies(src: Sources) -> list[str]:
    return src.glob(f"{SYS}/cpufreq/policy[0-9]*")


def collect(src: Sources) -> dict:
    pols = policies(src)
    d: dict = {}
    if not pols:
        d["cpufreq"] = unavailable("no cpufreq policies (VM or cpufreq disabled)")
    for key, f in FIELDS.items():
        per = {}
        for p in pols:
            v = src.read(f"{p}/{f}")
            if v is not None:
                per[p.rsplit("/", 1)[1]] = _val(v)
        if per:
            d[key] = collapse(per)
    base = {}
    for p in pols:
        v = src.read(f"{p}/base_frequency") or src.read(f"{p}/amd_pstate_nominal_freq")
        if v is not None:
            base[p.rsplit("/", 1)[1]] = _val(v)
    if base:
        d["base_khz"] = collapse(base)
    d["boost"] = boost(src)
    for drv in ("amd_pstate", "intel_pstate"):
        if src.exists(f"{SYS}/{drv}"):
            d[drv] = {f: src.get(f"{SYS}/{drv}/{f}") for f in ("status", "prefcore") if
                      src.exists(f"{SYS}/{drv}/{f}") or f == "status"}
    idle = {"driver": src.get(f"{SYS}/cpuidle/current_driver"), "governor": src.get(f"{SYS}/cpuidle/current_governor")}
    states = []
    for s in src.glob(f"{SYS}/cpu0/cpuidle/state[0-9]*"):
        states.append({"name": src.get(f"{s}/name"), "disable": src.get_int(f"{s}/disable"),
                       "latency_us": src.get_int(f"{s}/latency")})
    idle["states"] = states or unavailable("no cpu0/cpuidle states")
    d["cpuidle"] = idle
    return d
