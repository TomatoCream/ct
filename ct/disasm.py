"""Disassembly check: each method's hot loop contains its expected instruction.

Each method is one symbol, ct_write_<name>, in ct-core. objdump -d
(Intel syntax) gives its body; a regex per method says what must be there and,
for the scalar baselines, what must not.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field

VEC = r"[xyz]mm\d+"
# GCC and clang pick different mnemonics for the same integer vector store.
VST = r"(?:vmovdq[au]\w*|vmova?u?ps|vmovaps|vmovups|vmovapd|vmovupd)"
VNT = r"vmovnt(?:dq|ps|pd)"


@dataclass
class Rule:
    must: list[str]
    must_not: list[str] = field(default_factory=list)
    record_only: bool = False  # autovec: report what the compiler chose


RULES: dict[str, Rule] = {
    "byte_loop": Rule([r"mov\s+BYTE PTR \["], [VEC]),
    "u64_loop": Rule([r"mov\s+QWORD PTR \["], [VEC]),
    "u64_unroll8": Rule([r"mov\s+QWORD PTR \[[^\]]*\+0x38\]"], [VEC]),
    "autovec": Rule([VST + r"\s+[XYZ]MMWORD PTR \["], record_only=True),
    "memset": Rule([r"call\s+.*memset"]),
    "avx2": Rule([VST + r"\s+YMMWORD PTR \["]),
    "avx2_nt": Rule([VNT + r"\s+YMMWORD PTR \["]),
    "avx512": Rule([VST + r"\s+ZMMWORD PTR \["]),
    "avx512_nt": Rule([VNT + r"\s+ZMMWORD PTR \["]),
    "rep_stosb": Rule([r"rep stos"]),
    "pwrite": Rule([r"call\s+.*pwrite"]),
    "memcpy": Rule([r"call\s+.*memcpy"]),
    "avx2_copy": Rule([VST + r"\s+YMMWORD PTR \["]),
    "avx512_copy": Rule([VST + r"\s+ZMMWORD PTR \["]),
    "avx512_nt_copy": Rule([VNT + r"\s+ZMMWORD PTR \["]),
    "rep_movsb": Rule([r"rep movs"]),
    # latency: 8 dependent loads per unrolled iteration, no vector code
    "latency": Rule([r"(?:mov\s+r\w+,QWORD PTR \[r\w+\][^\n]*\n[^\n]*){8}"], [VEC]),
}


def function_bodies(binary: str) -> dict[str, str]:
    """symbol -> disassembly text, for every ct_write_* function."""
    out = subprocess.run(
        ["objdump", "-d", "-C", "-M", "intel", "--no-show-raw-insn", binary],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    bodies: dict[str, str] = {}
    cur = None
    for line in out.splitlines():
        m = re.match(r"^[0-9a-f]+ <(ct_write_\w+|latency::chase\(.*\))>:$", line)
        if m:
            cur = "ct_latency_chase" if m.group(1).startswith("latency::chase") else m.group(1)
            bodies[cur] = ""
        elif re.match(r"^[0-9a-f]+ <", line):
            cur = None
        elif cur:
            bodies[cur] += line + "\n"
    return bodies


def vector_width(body: str) -> str:
    for w, reg in (("zmm", "ZMMWORD"), ("ymm", "YMMWORD"), ("xmm", "XMMWORD")):
        if reg in body:
            return w
    return "scalar"


def check(binary: str) -> dict[str, dict]:
    """method -> {ok, found, missing, forbidden, vector_width}; ok=None if not compiled in."""
    bodies = function_bodies(binary)
    res: dict[str, dict] = {}
    for name, rule in RULES.items():
        body = bodies.get("ct_latency_chase" if name == "latency" else f"ct_write_{name}")
        if body is None:
            res[name] = {"ok": None, "reason": "not compiled in"}
            continue
        missing = [p for p in rule.must if not re.search(p, body)]
        forbidden = [p for p in rule.must_not if re.search(p, body)]
        ok = not missing and not forbidden
        res[name] = {
            "ok": True if rule.record_only else ok,
            "expected_found": ok,
            "missing": missing,
            "forbidden": forbidden,
            "vector_width": vector_width(body),
        }
    return res
