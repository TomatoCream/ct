"""security: CPU vulnerability / mitigation status."""

from ..sources import Sources, unavailable

SECTION = "security"
CATEGORY = "platform"


def collect(src: Sources) -> dict:
    v = {p.rsplit("/", 1)[1]: src.get(p) for p in src.glob("/sys/devices/system/cpu/vulnerabilities/*")}
    return {"vulnerabilities": v or unavailable("no /sys/devices/system/cpu/vulnerabilities")}
