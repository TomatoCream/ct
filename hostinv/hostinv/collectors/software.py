"""software: tool versions; the repository the collection ran in."""

import platform

from ..sources import Sources, unavailable

SECTION = "software"
CATEGORY = "software"
TOOLS = {"perf": ["perf", "--version"], "strace": ["strace", "-V"], "gcc": ["gcc", "--version"],
         "clang": ["clang", "--version"], "cmake": ["cmake", "--version"]}


def first_line(src: Sources, argv: list[str]) -> object:
    out, why = src.run(argv)
    if out is None:
        return unavailable(why)
    return (out.strip().splitlines() or [""])[0]


def collect(src: Sources) -> dict:
    d: dict = {"tools": {k: first_line(src, v) for k, v in TOOLS.items()}}
    d["tools"]["python"] = src.fact("python", platform.python_version)
    desc, why = src.run(["git", "describe", "--always", "--dirty"])
    if desc:
        head, _ = src.run(["git", "rev-parse", "HEAD"])
        d["repository"] = {"describe": desc.strip(), "commit": head.strip() if head else unavailable("rev-parse")}
    else:
        d["repository"] = unavailable(why or "not in a git repository")
    return d
