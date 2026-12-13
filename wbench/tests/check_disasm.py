"""CTest: every method's hot loop contains its expected instruction."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wbench.disasm import check  # noqa: E402

res = check(sys.argv[1])
bad = 0
for name, r in res.items():
    status = {True: "ok", False: "FAIL", None: "skip"}[r["ok"]]
    print(f"{status:4} {name:15} {r.get('vector_width', '')} {r.get('missing') or ''} {r.get('forbidden') or ''}")
    bad += r["ok"] is False
sys.exit(1 if bad else 0)
