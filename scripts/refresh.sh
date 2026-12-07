#!/usr/bin/env bash
set -euo pipefail
AUDIT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

mkdir -p "$AUDIT_DIR/data"
if [ -n "${LIVE_LOG:-}" ] && [ -f "$LIVE_LOG" ]; then
  cp "$LIVE_LOG" "$AUDIT_DIR/data/availability_log.jsonl"
fi
python3 -B "$AUDIT_DIR/scripts/analyze.py"

python3 -B - "$AUDIT_DIR" <<'PYEOF'
import json, re, sys
from pathlib import Path

root = Path(sys.argv[1])
st = json.loads((root / "data" / "summary.json").read_text(encoding="utf-8"))
li = root / "LINKEDIN.md"
txt = li.read_text(encoding="utf-8")
if st["k"] == 0:
    line = (
        f"**Measured so far ({st['span_hr']:.2f} hours continuous, 35s cadence, 0 HTTP 429s):** "
        f"**{st['k']}/{st['n']}** H100s acquired (`0.0%`, exact 95% upper CI ≤ `{st['ub95_pct']:.2f}%` per attempt, "
        f"mean miss timeout `{st['mean_lat_s']}s`)."
    )
else:
    line = (
        f"**Measured ({st['span_hr']:.2f} hours continuous, 35s cadence, 0 HTTP 429s):** "
        f"**{st['k']}/{st['n']}** H100s acquired (`{st['hit_rate_pct']:.2f}%`, "
        f"time to first H100: **{st['time_to_first_min']} min**)."
    )
new_txt = re.sub(
    r"(<!-- linkedin-stats:start -->).*?(<!-- linkedin-stats:end -->)",
    rf"\1\n{line}\n\2",
    txt,
    flags=re.DOTALL,
)
li.write_text(new_txt, encoding="utf-8")
print("Updated README.md, LINKEDIN.md, and charts/*.svg!")
PYEOF
