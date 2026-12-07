#!/usr/bin/env python3
"""Reproducible statistical analysis & pure-SVG chart generator for Colab H100 API availability.

Reads `data/availability_log.jsonl` (sanitized, zero PII/secrets), computes exact Clopper-Pearson
binomial confidence intervals, timeout statistics, and queueing/hoarding models, regenerates
`charts/h100_availability_timeline.svg` and `charts/queueing_hoarding_math.svg`, and refreshes
the live stats block in `README.md` and `LINKEDIN.md`.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "availability_log.jsonl"
CU_PATH = ROOT / "data" / "cu_ledger.jsonl"
CHARTS_DIR = ROOT / "charts"
README_PATH = ROOT / "README.md"
LINKEDIN_PATH = ROOT / "LINKEDIN.md"


def load_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _binom_cdf(k: int, n: int, p: float) -> float:
    """Exact binomial CDF P(X <= k) for X ~ Bin(n, p) using log-space terms (no scipy required)."""
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 1.0 if k >= n else 0.0
    lp = math.log(p)
    lq = math.log1p(-p)
    ln_fact_n = math.lgamma(n + 1)
    total = 0.0
    for i in range(0, k + 1):
        log_term = ln_fact_n - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq
        total += math.exp(log_term)
    return min(1.0, total)


def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """Exact one-sided (1-alpha) Clopper-Pearson upper confidence bound on Bernoulli p."""
    if n <= 0 or k >= n:
        return 1.0
    if k == 0:
        return 1.0 - (alpha ** (1.0 / n))
    # Solve P(Bin(n, p) <= k) = alpha via bisection on [k/n, 1.0]
    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if _binom_cdf(k, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def clopper_pearson_upper_k0(n: int, alpha: float = 0.05) -> float:
    """Exact one-sided (1-alpha) upper confidence bound when k == 0 successes in n Bernoulli trials."""
    return clopper_pearson_upper(0, n, alpha)


def compute_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    hits = [r for r in rows if r.get("available")]
    k = len(hits)
    n_429 = sum(1 for r in rows if "429" in str(r.get("reason", "")))
    n_no_rt = sum(1 for r in rows if "NO_RUNTIMES" in str(r.get("reason", "")))
    latencies = [float(r["elapsed_s"]) for r in rows if "elapsed_s" in r]
    mean_lat = sum(latencies) / len(latencies) if latencies else 0.0
    min_lat = min(latencies) if latencies else 0.0
    max_lat = max(latencies) if latencies else 0.0

    t0 = datetime.fromisoformat(rows[0]["ts_utc"].replace("Z", "+00:00")) if n else None
    t1 = datetime.fromisoformat(rows[-1]["ts_utc"].replace("Z", "+00:00")) if n else None
    span_min = (t1 - t0).total_seconds() / 60.0 if (t0 and t1) else 0.0
    span_hr = span_min / 60.0

    # Actual inter-attempt spacing (ignore multi-minute restart gaps > 120s when reporting nominal cadence)
    dts = []
    for a, b in zip(rows[:-1], rows[1:]):
        ta = datetime.fromisoformat(a["ts_utc"].replace("Z", "+00:00"))
        tb = datetime.fromisoformat(b["ts_utc"].replace("Z", "+00:00"))
        dt = (tb - ta).total_seconds()
        if 0 < dt <= 120.0:
            dts.append(dt)
    mean_cadence = sum(dts) / len(dts) if dts else 35.0

    # Hourly rollup & 6-hour global UTC timezone quadrants
    by_hour: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "hits": 0, "429": 0})
    quadrants = {
        "00-06 UTC (US Eve / Asia AM)": {"n": 0, "hits": 0},
        "06-12 UTC (EU AM / Asia PM)": {"n": 0, "hits": 0},
        "12-18 UTC (EU PM / US AM)": {"n": 0, "hits": 0},
        "18-24 UTC (US PM / EU Night)": {"n": 0, "hits": 0},
    }
    q_keys = list(quadrants.keys())
    for r in rows:
        hk = r["ts_utc"][:13] + ":00Z"
        hr_int = int(r["ts_utc"][11:13])
        qk = q_keys[hr_int // 6]
        by_hour[hk]["n"] += 1
        quadrants[qk]["n"] += 1
        if r.get("available"):
            by_hour[hk]["hits"] += 1
            quadrants[qk]["hits"] += 1
        if "429" in str(r.get("reason", "")):
            by_hour[hk]["429"] += 1

    ub95 = clopper_pearson_upper(k, n, 0.05)
    ub99 = clopper_pearson_upper(k, n, 0.01)

    # Spendability / objective-conformity feasibility bounds derived strictly from exact 95% upper bound ub95
    # (Conservative: actual wait is AT LEAST this long / human hit probability is AT MOST this high at 95% confidence)
    poller_min_expected_wait_hr = (mean_cadence / ub95) / 3600.0 if ub95 > 0 else float("inf")
    human_1day_max_prob_pct = 100.0 * (1.0 - ((1.0 - ub95) ** 10))
    human_90day_max_prob_pct = 100.0 * (1.0 - ((1.0 - ub95) ** 900))
    human_min_median_wait_days = (math.log(2.0) / (-10.0 * math.log1p(-ub95))) if (0 < ub95 < 1.0) else 0.0
    quadrants_covered = sum(1 for v in quadrants.values() if v["n"] >= 550)

    time_to_first_min = None
    if hits and t0:
        th = datetime.fromisoformat(hits[0]["ts_utc"].replace("Z", "+00:00"))
        time_to_first_min = (th - t0).total_seconds() / 60.0

    return {
        "n": n,
        "k": k,
        "hit_rate_pct": (100.0 * k / n) if n else 0.0,
        "n_no_runtimes": n_no_rt,
        "n_429": n_429,
        "start_utc": rows[0]["ts_utc"] if n else "n/a",
        "end_utc": rows[-1]["ts_utc"] if n else "n/a",
        "span_min": round(span_min, 1),
        "span_hr": round(span_hr, 2),
        "mean_cadence_s": round(mean_cadence, 2),
        "mean_lat_s": round(mean_lat, 2),
        "min_lat_s": round(min_lat, 2),
        "max_lat_s": round(max_lat, 2),
        "ub95_pct": round(100.0 * ub95, 4),
        "ub99_pct": round(100.0 * ub99, 4),
        "poller_min_expected_wait_hr": round(poller_min_expected_wait_hr, 2),
        "human_1day_max_prob_pct": round(human_1day_max_prob_pct, 2),
        "human_90day_max_prob_pct": round(human_90day_max_prob_pct, 2),
        "human_min_median_wait_days": round(human_min_median_wait_days, 1),
        "quadrants_covered": quadrants_covered,
        "by_quadrant": quadrants,
        "time_to_first_min": round(time_to_first_min, 1) if time_to_first_min is not None else None,
        "by_hour": dict(sorted(by_hour.items())),
    }


def render_timeline_svg(rows: list[dict[str, Any]], st: dict[str, Any]) -> str:
    """Clean, high-contrast 2-panel SVG: (Top) Probe timeline & server timeout; (Bottom) Exact 95% CI upper bound."""
    W, H = 960, 520
    bg = "#0f172a"
    panel = "#1e293b"
    grid = "#334155"
    fg = "#f8fafc"
    muted = "#94a3b8"
    red = "#f43f5e"
    green = "#10b981"
    amber = "#f59e0b"
    cyan = "#38bdf8"

    n = max(1, len(rows))
    # Panel 1: Probe latency & outcome (y: 95..255, x: 80..910)
    x0, x1 = 80, 910
    y0, y1 = 95, 250
    pw = x1 - x0
    ph = y1 - y0
    max_y = max(40.0, max((float(r["elapsed_s"]) for r in rows), default=35.0) + 4.0)

    bars = []
    step = pw / max(1, n)
    bar_w = max(2.0, min(14.0, step * 0.72))
    for i, r in enumerate(rows):
        lat = float(r["elapsed_s"])
        bh = (lat / max_y) * ph
        bx = x0 + i * step + (step - bar_w) / 2.0
        by = y1 - bh
        col = green if r.get("available") else (amber if "429" in str(r.get("reason", "")) else red)
        bars.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="{col}" rx="1.5" opacity="0.9"/>')

    # Panel 2: Exact 95% upper CI decay curve as N grows (y: 315..465, x: 80..910)
    cy0, cy1 = 315, 465
    ch = cy1 - cy0
    pts = []
    for i in range(1, n + 1):
        ub = clopper_pearson_upper_k0(i, 0.05) * 100.0
        px = x0 + ((i - 1) / max(1, n - 1)) * pw if n > 1 else x0
        py = cy1 - (min(100.0, ub) / 100.0) * ch
        pts.append(f"{px:.1f},{py:.1f}")
    poly = " ".join(pts)

    ub_str = f"≤ {st['ub95_pct']:.2f}%" if st["ub95_pct"] is not None else f"{st['hit_rate_pct']:.2f}%"
    subtitle = (
        f"Endpoint: POST colaboratory.googleapis.com/v1beta/runtimes (H100, SHAPE_STANDARD) | "
        f"Window: {st['start_utc']} → {st['end_utc']} ({st['span_min']} min)"
    )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">
  <rect width="{W}" height="{H}" fill="{bg}" rx="12"/>
  <text x="36" y="38" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="20" font-weight="700">
    Google Colab H100 Pure-API Availability Audit: {st['k']}/{st['n']} Acquired ({st['hit_rate_pct']:.1f}%) | {st['n_429']} HTTP 429s
  </text>
  <text x="36" y="60" fill="{muted}" font-family="ui-monospace, monospace" font-size="12">{subtitle}</text>

  <!-- Panel 1 -->
  <rect x="36" y="74" width="888" height="198" fill="{panel}" rx="8"/>
  <text x="52" y="94" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Per-Attempt Server Timeout &amp; Outcome (Mean miss: {st['mean_lat_s']}s | Cadence: {st['mean_cadence_s']}s under 2 req/min quota)
  </text>
  <line x1="{x0}" y1="{y1}" x2="{x1}" y2="{y1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{x0}" y1="{y1 - (32.0/max_y)*ph:.1f}" x2="{x1}" y2="{y1 - (32.0/max_y)*ph:.1f}" stroke="{amber}" stroke-width="1" stroke-dasharray="5,4"/>
  <text x="{x1 - 215}" y="{y1 - (32.0/max_y)*ph - 5:.1f}" fill="{amber}" font-family="ui-monospace, monospace" font-size="11">~31.9s assignWithRetry deadline</text>
  <text x="44" y="{y1 + 4}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0s</text>
  <text x="40" y="{y0 + 12}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">{int(max_y)}s</text>
  {"".join(bars)}
  <rect x="700" y="80" width="10" height="10" fill="{red}" rx="2"/>
  <text x="715" y="89" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">NO_RUNTIMES</text>
  <rect x="815" y="80" width="10" height="10" fill="{green}" rx="2"/>
  <text x="830" y="89" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">ACQUIRED</text>

  <!-- Panel 2 -->
  <rect x="36" y="288" width="888" height="202" fill="{panel}" rx="8"/>
  <text x="52" y="308" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Exact Binomial 95% Upper Confidence Bound on Per-Attempt H100 Availability (Current: {ub_str} at N={st['n']})
  </text>
  <line x1="{x0}" y1="{cy1}" x2="{x1}" y2="{cy1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{x0}" y1="{cy1 - 0.5*ch:.1f}" x2="{x1}" y2="{cy1 - 0.5*ch:.1f}" stroke="{grid}" stroke-width="1" stroke-dasharray="3,4"/>
  <line x1="{x0}" y1="{cy1 - 0.1*ch:.1f}" x2="{x1}" y2="{cy1 - 0.1*ch:.1f}" stroke="{grid}" stroke-width="1" stroke-dasharray="3,4"/>
  <text x="42" y="{cy1 + 4}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0%</text>
  <text x="38" y="{cy1 - 0.1*ch + 4:.1f}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">10%</text>
  <text x="38" y="{cy1 - 0.5*ch + 4:.1f}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">50%</text>
  <text x="34" y="{cy0 + 10}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">100%</text>
  <polyline fill="none" stroke="{cyan}" stroke-width="2.5" points="{poly}"/>
  <text x="{x0}" y="483" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">Attempt #1</text>
  <text x="{x1 - 75}" y="483" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">Attempt #{st['n']}</text>
</svg>
'''
    return svg


def render_math_svg() -> str:
    """Clean 2-panel systems math SVG: (Left) Whack-a-mole blind penalty; (Right) Hoarding equilibrium wait."""
    W, H = 960, 420
    bg = "#0f172a"
    panel = "#1e293b"
    grid = "#334155"
    fg = "#f8fafc"
    muted = "#94a3b8"
    red = "#f43f5e"
    amber = "#f59e0b"
    cyan = "#38bdf8"
    green = "#10b981"

    # Left panel: K acceptable GPU tiers (K=1..5), sweep time = 35 * K, blind fraction = (K-1)/K
    lx0, lx1, ly0, ly1 = 76, 445, 115, 345
    lw, lh = lx1 - lx0, ly1 - ly0
    left_bars = []
    for idx, k in enumerate([1, 2, 3, 4, 5]):
        sweep = 35 * k
        blind = int(round(100 * (k - 1) / k))
        bh = (sweep / 200.0) * lh
        bx = lx0 + 16 + idx * 70
        by = ly1 - bh
        col = cyan if k == 1 else (amber if k <= 3 else red)
        left_bars.append(
            f'<rect x="{bx}" y="{by:.1f}" width="44" height="{bh:.1f}" fill="{col}" rx="4"/>'
            f'<text x="{bx+22}" y="{by-6:.1f}" text-anchor="middle" fill="{fg}" font-family="ui-monospace, monospace" font-size="11">{sweep}s</text>'
            f'<text x="{bx+22}" y="{by+16:.1f}" text-anchor="middle" fill="{bg}" font-family="ui-monospace, monospace" font-size="10" font-weight="700">{blind}%</text>'
            f'<text x="{bx+22}" y="{ly1+16}" text-anchor="middle" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">K={k}</text>'
        )

    # Right panel: Expected Wait E[W] = H * (N_wait / C) for H=2h (FIFO / honest) vs H=8h vs H=16h (hoarding)
    rx0, rx1, ry0, ry1 = 540, 910, 115, 345
    rw, rh = rx1 - rx0, ry1 - ry0
    max_w = 16.0  # hours
    curves = []
    for h_val, col, label in [(2.0, green, "H=2h (Honest short runs)"), (8.0, amber, "H=8h (Moderate hold)"), (16.0, red, "H=16h (Rational hoarding)")]:
        pts = []
        for step_i in range(21):
            ratio = step_i * 0.05  # N_wait / C in [0.0, 1.0]
            ew = min(max_w, h_val * ratio)
            px = rx0 + ratio * rw
            py = ry1 - (ew / max_w) * rh
            pts.append(f"{px:.1f},{py:.1f}")
        curves.append(f'<polyline fill="none" stroke="{col}" stroke-width="3" points="{" ".join(pts)}"/>')

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">
  <rect width="{W}" height="{H}" fill="{bg}" rx="12"/>
  <text x="36" y="38" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="19" font-weight="700">
    Why Colab&apos;s Missing Queue + 2 req/min Cap Causes Whack-a-Mole &amp; Card Hoarding
  </text>
  <text x="36" y="58" fill="{muted}" font-family="ui-monospace, monospace" font-size="12">
    Derived from Google Service Usage quota (create_runtime_requests = 2/min/user total) &amp; Little&apos;s Law (E[Wait] = H * N_wait / C)
  </text>

  <!-- Left Panel -->
  <rect x="36" y="76" width="430" height="316" fill="{panel}" rx="8"/>
  <text x="52" y="98" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    1. Multi-GPU Whack-a-Mole Penalty (No Preference List)
  </text>
  <text x="52" y="114" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">
    Full sweep time (top) &amp; % time blind to preferred GPU (inside bar)
  </text>
  <line x1="{lx0}" y1="{ly1}" x2="{lx1}" y2="{ly1}" stroke="{grid}" stroke-width="1"/>
  {"".join(left_bars)}
  <text x="250" y="380" text-anchor="middle" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">
    Acceptable GPU types K (35s/card under 2/min global cap)
  </text>

  <!-- Right Panel -->
  <rect x="494" y="76" width="430" height="316" fill="{panel}" rx="8"/>
  <text x="510" y="98" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    2. Hoarding Multiplier: E[Wait] = H × (N_wait / C)
  </text>
  <text x="510" y="114" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">
    Expiring CUs ($0 marginal idle cost) push hold time H from 2h → 16h
  </text>
  <line x1="{rx0}" y1="{ry1}" x2="{rx1}" y2="{ry1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{rx0}" y1="{ry0}" x2="{rx0}" y2="{ry1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{rx0}" y1="{ry1 - 0.5*rh:.1f}" x2="{rx1}" y2="{ry1 - 0.5*rh:.1f}" stroke="{grid}" stroke-width="1" stroke-dasharray="3,4"/>
  <text x="{rx0-8}" y="{ry1+4}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0h</text>
  <text x="{rx0-8}" y="{ry1 - 0.5*rh + 4:.1f}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">8h</text>
  <text x="{rx0-8}" y="{ry0+10}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">16h</text>
  <text x="{rx0}" y="{ry1+16}" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0.0</text>
  <text x="{rx0+rw/2:.0f}" y="{ry1+16}" text-anchor="middle" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0.5</text>
  <text x="{rx1}" y="{ry1+16}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">1.0</text>
  <text x="{rx0+rw/2:.0f}" y="380" text-anchor="middle" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="11">
    Excess Contender Ratio (N_wait / Fleet Size C)
  </text>
  {"".join(curves)}
  <rect x="556" y="128" width="10" height="10" fill="{red}" rx="2"/>
  <text x="572" y="137" fill="{fg}" font-family="ui-sans-serif, sans-serif" font-size="11">H = 16h (hoarding equilibrium)</text>
  <rect x="556" y="146" width="10" height="10" fill="{amber}" rx="2"/>
  <text x="572" y="155" fill="{fg}" font-family="ui-sans-serif, sans-serif" font-size="11">H = 8h (moderate pinning)</text>
  <rect x="556" y="164" width="10" height="10" fill="{green}" rx="2"/>
  <text x="572" y="173" fill="{fg}" font-family="ui-sans-serif, sans-serif" font-size="11">H = 2h (honest FIFO turnover)</text>
</svg>
'''
    return svg


def render_cu_svg(cu_rows: list[dict[str, Any]]) -> str:
    """Clean 2-panel SVG tracking Compute Unit balance accumulation vs live burn rate over time."""
    W, H = 960, 440
    bg = "#0f172a"
    panel = "#1e293b"
    grid = "#334155"
    fg = "#f8fafc"
    muted = "#94a3b8"
    cyan = "#38bdf8"
    green = "#10b981"
    amber = "#f59e0b"

    if not cu_rows:
        cu_rows = [{"ts_utc": "n/a", "balance_cu": 0.0, "rate_cu_per_hr": 0.0, "active_assignments": 0}]

    bals = [float(r["balance_cu"]) for r in cu_rows]
    rates = [float(r.get("rate_cu_per_hr", 0.0)) for r in cu_rows]
    b_start, b_now = bals[0], bals[-1]
    b_delta = b_now - b_start
    r_max = max(20.0, max(rates) * 1.15)
    b_min_v = min(bals)
    b_max_v = max(bals)
    pad = max(25.0, (b_max_v - b_min_v) * 0.25)
    y_lo = max(0.0, b_min_v - pad)
    y_hi = b_max_v + pad

    x0, x1 = 90, 910
    pw = x1 - x0

    # Top panel: Balance (y: 105..245)
    ty0, ty1 = 105, 245
    th = ty1 - ty0
    b_pts = []
    b_dots = []
    n = len(cu_rows)
    for i, r in enumerate(cu_rows):
        px = x0 + (i / max(1, n - 1)) * pw if n > 1 else (x0 + x1) / 2.0
        py = ty1 - ((float(r["balance_cu"]) - y_lo) / max(1e-6, y_hi - y_lo)) * th
        b_pts.append(f"{px:.1f},{py:.1f}")
        if n <= 60 or i in (0, n - 1):
            b_dots.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="{cyan}"/>')

    # Bottom panel: Burn rate CU/hr (y: 295..395)
    by0, by1 = 295, 395
    bh_tot = by1 - by0
    r_pts = []
    for i, r in enumerate(cu_rows):
        px = x0 + (i / max(1, n - 1)) * pw if n > 1 else (x0 + x1) / 2.0
        py = by1 - (float(r.get("rate_cu_per_hr", 0.0)) / r_max) * bh_tot
        r_pts.append(f"{px:.1f},{py:.1f}")

    span_str = f"{cu_rows[0]['ts_utc']} → {cu_rows[-1]['ts_utc']} ({n} snapshots)"
    peak_rate = max(rates)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">
  <rect width="{W}" height="{H}" fill="{bg}" rx="12"/>
  <text x="36" y="38" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="20" font-weight="700">
    Account Compute Units Balance &amp; Live Burn Rate: {b_now:,.2f} CUs ({b_delta:+.2f} Δ | Peak burn: {peak_rate:.2f} CU/hr)
  </text>
  <text x="36" y="60" fill="{muted}" font-family="ui-monospace, monospace" font-size="12">
    Source: live ccu-info snapshots (15-min intervals) | {span_str}
  </text>

  <!-- Top panel: Balance -->
  <rect x="36" y="74" width="888" height="190" fill="{panel}" rx="8"/>
  <text x="52" y="96" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Compute Unit Balance Over Time (Monthly Grants Accumulating vs Actual Spend)
  </text>
  <line x1="{x0}" y1="{ty1}" x2="{x1}" y2="{ty1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{x0}" y1="{(ty0+ty1)/2:.1f}" x2="{x1}" y2="{(ty0+ty1)/2:.1f}" stroke="{grid}" stroke-width="1" stroke-dasharray="3,4"/>
  <text x="{x0-8}" y="{ty1+4}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">{y_lo:,.0f}</text>
  <text x="{x0-8}" y="{(ty0+ty1)/2+4:.1f}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">{(y_lo+y_hi)/2:,.0f}</text>
  <text x="{x0-8}" y="{ty0+10}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">{y_hi:,.0f}</text>
  <polyline fill="none" stroke="{cyan}" stroke-width="2.5" points="{" ".join(b_pts)}"/>
  {"".join(b_dots)}

  <!-- Bottom panel: Burn rate -->
  <rect x="36" y="276" width="888" height="140" fill="{panel}" rx="8"/>
  <text x="52" y="296" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Measured Consumption Rate (CU/hr): Flatline at 0.00 While Waiting on NO_RUNTIMES
  </text>
  <line x1="{x0}" y1="{by1}" x2="{x1}" y2="{by1}" stroke="{grid}" stroke-width="1"/>
  <line x1="{x0}" y1="{by1 - (15.0/r_max)*bh_tot:.1f}" x2="{x1}" y2="{by1 - (15.0/r_max)*bh_tot:.1f}" stroke="{amber}" stroke-width="1" stroke-dasharray="4,4"/>
  <text x="{x1-190}" y="{by1 - (15.0/r_max)*bh_tot - 4:.1f}" fill="{amber}" font-family="ui-monospace, monospace" font-size="10">~15 CU/hr est. H100 rate</text>
  <text x="{x0-8}" y="{by1+4}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">0</text>
  <text x="{x0-8}" y="{by0+10}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="11">{int(r_max)}</text>
  <polyline fill="none" stroke="{green}" stroke-width="2.5" points="{" ".join(r_pts)}"/>
  <text x="{x0}" y="410" fill="{muted}" font-family="ui-monospace, monospace" font-size="10">{cu_rows[0]['ts_utc']}</text>
  <text x="{x1}" y="410" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="10">{cu_rows[-1]['ts_utc']}</text>
</svg>
'''
    return svg


def render_countdown_svg(st: dict[str, Any]) -> str:
    """2-panel SVG: (Top) Log-log Clopper-Pearson 95%/99% bound decay & live position; (Bottom) Milestone countdown bars."""
    W, H = 960, 480
    bg = "#0f172a"
    panel = "#1e293b"
    grid = "#334155"
    fg = "#f8fafc"
    muted = "#94a3b8"
    cyan = "#38bdf8"
    purple = "#a78bfa"
    green = "#10b981"
    amber = "#f59e0b"
    rose = "#f43f5e"

    n = max(1, int(st["n"]))
    k = int(st["k"])
    cadence = float(st.get("mean_cadence_s") or 35.0)
    ub95_pct = float(st["ub95_pct"])
    ub99_pct = float(st["ub99_pct"])

    # Milestones: (label, target_n, target_hr, short_desc)
    milestones = [
        ("2h", 206, 2.0, "p ≤ 1.44% | Human ≥ 4.8d wait"),
        ("6h", 617, 6.0, "p ≤ 0.48% | Human ≥ 14.3d wait"),
        ("24h (Global)", 2469, 24.0, "p ≤ 0.12% | Human ≥ 57d wait (4/4 UTC)"),
        ("72h (3-Day)", 7406, 72.0, "p ≤ 0.04% | Poller ≥ 24h, Human ≤ 31% in 90d"),
        ("7d (Week)", 17280, 168.0, "p ≤ 0.017% | Poller ≥ 56h, Human ≤ 14% in 90d"),
    ]

    # Top panel: Log-Log decay curve for N in [10 .. 20000], p_pct in [0.01% .. 100%]
    x0, x1 = 84, 910
    y0, y1 = 104, 246
    pw, ph = x1 - x0, y1 - y0
    log_n_min, log_n_max = math.log10(10.0), math.log10(25000.0)
    log_p_min, log_p_max = math.log10(0.01), math.log10(100.0)  # 0.01% .. 100%

    def nx(nv: float) -> float:
        ln = math.log10(max(10.0, min(25000.0, nv)))
        return x0 + ((ln - log_n_min) / (log_n_max - log_n_min)) * pw

    def py(p_pct: float) -> float:
        lp = math.log10(max(0.01, min(100.0, p_pct)))
        return y1 - ((lp - log_p_min) / (log_p_max - log_p_min)) * ph

    # Curves (95% & 99% for k=0 theoretical reference)
    pts95_done, pts95_rem, pts99_all = [], [], []
    for i in range(120):
        nv = 10.0 ** (log_n_min + (i / 119.0) * (log_n_max - log_n_min))
        u95 = clopper_pearson_upper(0, max(1, int(round(nv))), 0.05) * 100.0
        u99 = clopper_pearson_upper(0, max(1, int(round(nv))), 0.01) * 100.0
        pt95 = f"{nx(nv):.1f},{py(u95):.1f}"
        pts99_all.append(f"{nx(nv):.1f},{py(u99):.1f}")
        if nv <= n:
            pts95_done.append(pt95)
        else:
            pts95_rem.append(pt95)
    cur_x = nx(n)
    cur_y = py(ub95_pct)
    cur_pt = f"{cur_x:.1f},{cur_y:.1f}"
    if k == 0:
        pts95_done.append(cur_pt)
        pts95_rem.insert(0, cur_pt)

    # Shaded completed area under 95% trajectory
    done_poly = " ".join(pts95_done) if len(pts95_done) >= 2 else f"{nx(10):.1f},{py(26):.1f} {cur_pt}"
    rem_poly = " ".join(pts95_rem) if len(pts95_rem) >= 2 else cur_pt
    all99_poly = " ".join(pts99_all)

    # Horizontal log-Y gridlines at 0.01%, 0.1%, 1%, 10%, 100%
    y_guides = []
    for val, lbl in [(0.01, "0.01%"), (0.1, "0.1%"), (1.0, "1%"), (10.0, "10%"), (100.0, "100%")]:
        gy = py(val)
        y_guides.append(
            f'<line x1="{x0}" y1="{gy:.1f}" x2="{x1}" y2="{gy:.1f}" stroke="{grid}" stroke-width="1" stroke-dasharray="3,4"/>'
            f'<text x="{x0-8}" y="{gy+4:.1f}" text-anchor="end" fill="{muted}" font-family="ui-monospace, monospace" font-size="10">{lbl}</text>'
        )

    # Vertical milestone guide lines
    m_guides = []
    for m_lbl, m_n, _, _ in milestones:
        mx = nx(m_n)
        crossed = (k == 0 and n >= m_n)
        col = green if crossed else amber
        short_tag = m_lbl.split()[0]
        m_guides.append(
            f'<line x1="{mx:.1f}" y1="{y0}" x2="{mx:.1f}" y2="{y1}" stroke="{col}" stroke-width="1" stroke-dasharray="4,4" opacity="0.65"/>'
            f'<text x="{mx:.1f}" y="{y1+14}" text-anchor="middle" fill="{col}" font-family="ui-monospace, monospace" font-size="10">{short_tag}</text>'
        )

    # Bottom panel: 5 crisp progress countdown bars (y: 298 .. 450)
    bar_x0, bar_w = 192, 470
    bars_svg = []
    for idx, (m_lbl, m_n, m_hr, m_desc) in enumerate(milestones):
        by = 304 + idx * 30
        frac = min(1.0, n / float(m_n))
        fill_w = max(4.0, frac * bar_w)
        crossed = (k == 0 and n >= m_n)
        if k > 0:
            bar_col = green
            status_txt = f"H100 acquired ({k}/{n})"
        elif crossed:
            bar_col = green
            status_txt = "CROSSED ✓ (100%)"
        else:
            bar_col = cyan if idx <= 2 else amber
            rem_hr = max(0.0, (m_n - n) * cadence / 3600.0)
            if rem_hr < 48.0:
                rem_str = f"{rem_hr:.1f}h left"
            else:
                rem_str = f"{rem_hr/24.0:.1f}d left"
            status_txt = f"{rem_str} ({frac*100:.1f}% | {n:,}/{m_n:,})"

        bars_svg.append(
            f'<text x="52" y="{by+13}" fill="{fg}" font-family="ui-monospace, monospace" font-size="11" font-weight="600">{m_lbl}</text>'
            f'<rect x="{bar_x0}" y="{by}" width="{bar_w}" height="18" fill="#0f172a" rx="4" stroke="{grid}" stroke-width="1"/>'
            f'<rect x="{bar_x0}" y="{by}" width="{fill_w:.1f}" height="18" fill="{bar_col}" rx="4" opacity="0.9"/>'
            f'<text x="{bar_x0 + bar_w + 12}" y="{by+13}" fill="{green if crossed else fg}" font-family="ui-monospace, monospace" font-size="11">{status_txt}</text>'
        )

    marker_col = rose if k == 0 else green
    marker_lbl = f"NOW: N={n:,}, p ≤ {ub95_pct:.2f}%"
    lbl_x = min(x1 - 155, max(x0 + 8, cur_x + 10))
    lbl_y = max(y0 + 16, cur_y - 10)

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">
  <rect width="{W}" height="{H}" fill="{bg}" rx="12"/>
  <text x="36" y="38" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="20" font-weight="700">
    Statistical Evidence Countdown: Clopper-Pearson 95% &amp; 99% Bounds (k={k}, N={n:,})
  </text>
  <text x="36" y="60" fill="{muted}" font-family="ui-monospace, monospace" font-size="12">
    Live 95% Upper Bound: p ≤ {ub95_pct:.3f}% (99%: ≤ {ub99_pct:.3f}%) | Human (10 clicks/day) median wait ≥ {st['human_min_median_wait_days']:.1f}d | {st['quadrants_covered']}/4 UTC quadrants
  </text>

  <!-- Top panel: Log-log Clopper-Pearson decay curve -->
  <rect x="36" y="74" width="888" height="196" fill="{panel}" rx="8"/>
  <text x="52" y="94" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Log-Scale Exact Clopper-Pearson Upper Bound Trajectory (N = 10 → 25,000 probes at {cadence:.0f}s cadence)
  </text>
  {"".join(y_guides)}
  {"".join(m_guides)}
  <polyline fill="none" stroke="{purple}" stroke-width="1.6" stroke-dasharray="4,3" opacity="0.75" points="{all99_poly}"/>
  <polyline fill="none" stroke="{cyan}" stroke-width="2.0" stroke-dasharray="5,4" opacity="0.5" points="{rem_poly}"/>
  <polyline fill="none" stroke="{cyan}" stroke-width="3.0" points="{done_poly}"/>
  <line x1="{cur_x:.1f}" y1="{y0}" x2="{cur_x:.1f}" y2="{y1}" stroke="{marker_col}" stroke-width="1.5" opacity="0.85"/>
  <circle cx="{cur_x:.1f}" cy="{cur_y:.1f}" r="5.5" fill="{marker_col}" stroke="{fg}" stroke-width="1.5"/>
  <text x="{lbl_x:.1f}" y="{lbl_y:.1f}" fill="{fg}" font-family="ui-monospace, monospace" font-size="11" font-weight="700">{marker_lbl}</text>
  <rect x="705" y="80" width="10" height="3" fill="{cyan}"/>
  <text x="720" y="86" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="10">95% CI upper</text>
  <rect x="815" y="80" width="10" height="3" fill="{purple}"/>
  <text x="830" y="86" fill="{muted}" font-family="ui-sans-serif, sans-serif" font-size="10">99% CI upper</text>

  <!-- Bottom panel: Live Milestone Countdown Bars -->
  <rect x="36" y="280" width="888" height="184" fill="{panel}" rx="8"/>
  <text x="52" y="298" fill="{fg}" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13" font-weight="600">
    Countdown to Pre-Registered Spendability Thresholds (Auto-Updated Every 15 Minutes)
  </text>
  {"".join(bars_svg)}
</svg>
'''
    return svg


def update_markers(path: Path, marker: str, body: str) -> None:
    if not path.exists():
        return
    txt = path.read_text(encoding="utf-8")
    pat = re.compile(rf"(<!-- {marker}:start -->).*?(<!-- {marker}:end -->)", flags=re.DOTALL)
    if pat.search(txt):
        new_txt = pat.sub(rf"\1\n{body}\n\2", txt)
        path.write_text(new_txt, encoding="utf-8")


def main() -> int:
    rows = load_rows(DATA_PATH)
    if not rows:
        print("No data rows in", DATA_PATH)
        return 1
    st = compute_stats(rows)
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    cu_rows = load_rows(CU_PATH)
    svg_tl = render_timeline_svg(rows, st)
    svg_math = render_math_svg()
    svg_cu = render_cu_svg(cu_rows)
    svg_cd = render_countdown_svg(st)
    ET.fromstring(svg_tl)
    ET.fromstring(svg_math)
    ET.fromstring(svg_cu)
    ET.fromstring(svg_cd)
    (CHARTS_DIR / "h100_availability_timeline.svg").write_text(svg_tl, encoding="utf-8")
    (CHARTS_DIR / "queueing_hoarding_math.svg").write_text(svg_math, encoding="utf-8")
    (CHARTS_DIR / "cu_balance_trend.svg").write_text(svg_cu, encoding="utf-8")
    (CHARTS_DIR / "confidence_countdown.svg").write_text(svg_cd, encoding="utf-8")
    (ROOT / "data" / "summary.json").write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")

    ub_line = (
        f"`<= {st['ub95_pct']:.3f}%` (95% CI) / `<= {st['ub99_pct']:.3f}%` (99% CI) "
        f"(exact binomial Clopper-Pearson upper bound for `k={st['k']}, n={st['n']}`)"
    )
    ttf_line = (
        f"`{st['time_to_first_min']} min`"
        if st["time_to_first_min"] is not None
        else f"`Still waiting ({st['span_min']} min / {st['span_hr']} hr elapsed)`"
    )

    md_block = (
        f"| Metric | Measured Value |\n"
        f"|---|---|\n"
        f"| **Observation Window (UTC)** | `{st['start_utc']}` → `{st['end_utc']}` (**{st['span_min']} min** / {st['span_hr']} hr) |\n"
        f"| **Clean `v1beta/runtimes` H100 Attempts** | **`{st['k']}/{st['n']}` acquired (`{st['hit_rate_pct']:.2f}%`)** |\n"
        f"| **HTTP 429 Rate-Limit Errors** | **`{st['n_429']}`** (paced cleanly at `{st['mean_cadence_s']}s` under Google's `2/min/user` cap) |\n"
        f"| **Mean Server-Side Timeout on Miss** | **`{st['mean_lat_s']}s`** (`min {st['min_lat_s']}s`, `max {st['max_lat_s']}s`) |\n"
        f"| **Exact Upper Bound on Per-Attempt `p`** | {ub_line} |\n"
        f"| **Time to First H100** | {ttf_line} |"
    )
    update_markers(README_PATH, "live-stats", md_block)

    # Live statistical spendability / objective-conformity feasibility table
    def _ms_status(req_hr: float, req_quads: int = 0) -> str:
        if st["k"] > 0:
            return f"H100 acquired (`{st['k']}/{st['n']}`, evaluate empirical rate)"
        ok = st["span_hr"] >= req_hr and st["quadrants_covered"] >= req_quads
        return "**CROSSED**" if ok else f"Pending ({st['span_hr']:.1f}h / {req_hr:g}h)"

    def _q_status(qn: int) -> str:
        if qn >= 550:
            return "**Covered** (full 6h window)"
        if qn > 0:
            return f"In progress ({qn} / 550)"
        return "Pending"

    q_lines = "\n".join(
        f"| `{qname}` | `{qv['hits']}/{qv['n']}` | {_q_status(qv['n'])} |"
        for qname, qv in st["by_quadrant"].items()
    )
    conf_block = (
        f"#### Live Derived Feasibility Bounds (95% Confidence, `k={st['k']}, n={st['n']}`)\n\n"
        f"| Empirical Spendability Metric | Live 95% Bound |\n"
        f"|---|---|\n"
        f"| **Max Per-Attempt H100 Hit Rate `p`** | **`<= {st['ub95_pct']:.3f}%`** (99% CI: `<= {st['ub99_pct']:.3f}%`) |\n"
        f"| **Min Expected Wait (24/7 Automated API Poller)** | **`>= {st['poller_min_expected_wait_hr']:.2f} hours`** per H100 |\n"
        f"| **Max 1-Day Hit Prob (Human, 10 manual clicks/day)** | **`<= {st['human_1day_max_prob_pct']:.2f}%`** |\n"
        f"| **Max 90-Day Hit Prob (Human, 10 clicks/day before CU expiry)** | **`<= {st['human_90day_max_prob_pct']:.2f}%`** |\n"
        f"| **Min Median Calendar Wait for 1st H100 (Human, 10 clicks/day)** | **`>= {st['human_min_median_wait_days']:.1f} days`** |\n"
        f"| **Global 6-Hour UTC Quadrants Fully Covered (`>=550` probes each)** | **`{st['quadrants_covered']}/4`** |\n\n"
        f"#### Pre-Registered Statistical Evidence Milestones (30-Day Continuous Run)\n\n"
        f"| Horizon (`k=0`) | Exact 95% Upper Bound `p` | Implied Human (10 clicks/day) Reality | Status |\n"
        f"|---|---:|---|---|\n"
        f"| **2 hours** (`~206` probes) | `<= 1.44%` | `<= 13.5%` chance/day; median wait `>= 4.8 days` | {_ms_status(2.0)} |\n"
        f"| **6 hours** (`~617` probes) | `<= 0.48%` | `<= 4.7%` chance/day; median wait `>= 14.3 days` | {_ms_status(6.0)} |\n"
        f"| **24 hours** (`~2,469` probes, **4/4 UTC quadrants**) | `<= 0.121%` | **Full global cycle:** median human wait **`>= 57 days`** (>63% of 90-day CU expiry!) | {_ms_status(24.0, 4)} |\n"
        f"| **72 hours** (`~7,406` probes, 3 global days) | `<= 0.040%` | Even 24/7 poller wait **`>= 24h`**; human **`<= 30.5%`** chance in entire 90-day window | {_ms_status(72.0, 4)} |\n"
        f"| **7 days** (`~17,280` probes, weekday + weekend) | `<= 0.017%` | 24/7 poller wait **`>= 56h`**; human **`<= 14.4%`** chance before all CUs expire | {_ms_status(168.0, 4)} |\n\n"
        f"#### Global Timezone Coverage (Eliminating Peak-Hour Bias)\n\n"
        f"| UTC Window | Acquired / Probes | Status |\n"
        f"|---|---:|---|\n"
        f"{q_lines}"
    )
    update_markers(README_PATH, "conformity-stats", conf_block)

    li_block = (
        f"**Measured so far ({st['span_hr']:.2f} hours continuous, {st['mean_cadence_s']:.0f}s cadence, {st['n_429']} HTTP 429s):** "
        f"**{st['k']}/{st['n']}** H100s acquired (`{st['hit_rate_pct']:.1f}%`, exact 95% upper CI ≤ `{st['ub95_pct']:.2f}%` per attempt, "
        f"mean miss timeout `{st['mean_lat_s']:.1f}s`, implied human 10-clicks/day median wait `>= {st['human_min_median_wait_days']:.1f} days`)."
    )
    update_markers(LINKEDIN_PATH, "linkedin-stats", li_block)
    print(json.dumps(st, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
