"""power: AC vs battery, platform profile, power-profiles-daemon, tuned."""

from ..sources import Sources, unavailable

SECTION = "power"
CATEGORY = "settings"
RULES = [("supplies", "volatile")]


def on_ac(src: Sources) -> tuple[object, list[dict]]:
    sup = []
    mains = []
    for p in src.glob("/sys/class/power_supply/*"):
        if (src.read(f"{p}/scope") or "").strip() == "Device":
            continue  # mice, keyboards
        t = src.read(f"{p}/type")
        e = {"name": p.rsplit("/", 1)[1], "type": t or unavailable(src.why(f"{p}/type"))}
        on = src.read(f"{p}/online")
        if on is not None:
            e["online"] = on.strip() == "1"
        st = src.read(f"{p}/status")
        if st is not None:
            e["status"] = st
        sup.append(e)
        if t == "Mains":
            mains.append(e.get("online", False))
    if not mains:
        return unavailable("no Mains power supply (desktop?)"), sup
    return any(mains), sup


def collect(src: Sources) -> dict:
    ac, sup = on_ac(src)
    d: dict = {"on_ac": ac, "supplies": sup}
    d["platform_profile"] = src.get("/sys/firmware/acpi/platform_profile")
    d["platform_profile_choices"] = src.get("/sys/firmware/acpi/platform_profile_choices")
    out, why = src.run(["powerprofilesctl", "get"])
    d["power_profiles_daemon"] = out.strip() if out else unavailable(why)
    out, why = src.run(["tuned-adm", "active"])
    d["tuned"] = out.strip() if out else unavailable(why)
    return d
