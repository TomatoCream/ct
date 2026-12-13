"""time: chrony (reference, stratum; offsets volatile), else timedatectl; PTP clocks."""

from ..sources import Sources, kv_lines, unavailable

SECTION = "time"
CATEGORY = "settings"
RULES = [("chrony.offset_s", "volatile"), ("chrony.last_offset_s", "volatile"), ("chrony.rms_offset_s", "volatile"),
         ("chrony.frequency_ppm", "volatile"), ("chrony.skew_ppm", "volatile"), ("chrony.leap", "volatile"),
         ("ntp_synchronized", "volatile")]
CHRONY = ["ref_id", "reference", "stratum", "ref_time", "offset_s", "last_offset_s", "rms_offset_s", "frequency_ppm",
          "residual_freq_ppm", "skew_ppm", "root_delay_s", "root_dispersion_s", "update_interval_s", "leap"]


def collect(src: Sources) -> dict:
    d: dict = {}
    out, why = src.run(["chronyc", "-c", "tracking"])
    if out:
        vals = out.strip().split(",")
        c = dict(zip(CHRONY, vals, strict=False))
        for k in ("offset_s", "last_offset_s", "rms_offset_s", "frequency_ppm", "skew_ppm"):
            try:
                c[k] = float(c[k])
            except (KeyError, ValueError):
                pass
        d["chrony"] = {k: c[k] for k in ("reference", "stratum", "offset_s", "last_offset_s", "rms_offset_s",
                                         "frequency_ppm", "skew_ppm", "leap") if k in c}
        if "stratum" in d["chrony"] and str(d["chrony"]["stratum"]).isdigit():
            d["chrony"]["stratum"] = int(d["chrony"]["stratum"])
        d["sync"] = "chrony"
    else:
        d["chrony"] = unavailable(why)
        t, why2 = src.run(["timedatectl", "show"])
        if t:
            kv = kv_lines(t, "=")
            d["sync"] = "timedatectl"
            d["ntp_synchronized"] = kv.get("NTPSynchronized", unavailable("no NTPSynchronized"))
            d["ntp"] = kv.get("NTP", unavailable("no NTP"))
        else:
            d["sync"] = unavailable(why2)
    ptp = {p.rsplit("/", 1)[1]: src.get(f"{p}/clock_name") for p in src.glob("/sys/class/ptp/*")}
    d["ptp"] = ptp
    return d
