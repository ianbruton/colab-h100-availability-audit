# The Google Colab GPU Casino: An Empirical Audit of Paid H100 Availability, `2 req/min` Quotas, and Why Expiring Compute Units Incentivize Idle Card Hoarding

*Note: This report and study was generated with Google Gemini Neon.*

> **TL;DR:** Google bundles **2,000 Compute Units/month** into Google AI Ultra (strict **90-day rolling expiration**, 6,000 CU max stack, non-refundable). Yet Google's official Colab REST API (`colaboratory.googleapis.com/v1beta/runtimes`) enforces a **global `2 requests/minute/user` cap across all GPU types combined**, exposes **no read-only availability endpoint**, supports **no ordered GPU preference list**, blocks server-side for **~31.9 seconds on every miss**, and provides **no server-side FIFO queue**. The predictable queueing-theory result: rational users hoard GPUs once acquired, fleet turnover collapses, and paying subscribers cannot spend their expiring compute without running continuous automated pollers.

All raw sanitized telemetry (`data/availability_log.jsonl`), verbatim sanitized API captures (`evidence/api_captures.md`), and analysis/chart scripts (`scripts/analyze.py`) are included in this repository so every figure can be independently reproduced.

---

## 1. Live Empirical Measurement (`colaboratory.googleapis.com/v1beta/runtimes`)

Using a paid Google AI Ultra account with **2,783.64 Compute Units** and confirmed entitlement `eligibleGpus: ["H100", "G4", "A100", "L4", "T4"]`, we logged continuous programmatic allocation attempts against Google's official async REST API (`POST https://colaboratory.googleapis.com/v1beta/runtimes`, `runtimeSpec: {variant: VARIANT_GPU, accelerator: H100, shape: SHAPE_STANDARD}`), paced cleanly at **35.0s intervals** (~1.71 req/min — safely below Google's `2/min` quota ceiling to guarantee zero self-inflicted rate limits):

<!-- live-stats:start -->
| Metric | Measured Value |
|---|---|
| **Observation Window (UTC)** | `2026-12-07T06:37:30Z` → `2026-12-07T08:33:01Z` (**115.5 min** / 1.93 hr) |
| **Clean `v1beta/runtimes` H100 Attempts** | **`0/199` acquired (`0.00%`)** |
| **HTTP 429 Rate-Limit Errors** | **`0`** (paced cleanly at `35.01s` under Google's `2/min/user` cap) |
| **Mean Server-Side Timeout on Miss** | **`31.9s`** (`min 31.83s`, `max 32.53s`) |
| **Exact 95% Upper Bound on Per-Attempt `p`** | `<= 1.49%` (exact binomial Clopper-Pearson 95% upper bound for `k=0, n=199`) |
| **Time to First H100** | `Still waiting (115.5 min / 1.93 hr elapsed)` |
<!-- live-stats:end -->

![Colab H100 Pure-API Availability Timeline](charts/h100_availability_timeline.svg)

*(Separately, prior to enabling the `v1beta` REST API, 4 attempts via Google's official `google-colab-cli` v0.8.1 legacy tunnel `/tun/m/assign` also returned `HTTP 503` at ~30.3s, and a 4-GPU simultaneous probe at 07:27 CET returned `NO_RUNTIMES` across `H100`, `G4`, `A100`, and `L4` — while immediately triggering `HTTP 429` on the 4th card.)*

---

## 2. Four Structural API Flaws Verified Directly Against Google's Endpoints

Every finding below is backed by verbatim sanitized responses in [`evidence/api_captures.md`](evidence/api_captures.md).

### Flaw 1: Global `2 requests/minute/user` Cap Across *All* GPU Types Combined
Querying Google's own Service Usage Quota API (`serviceusage.googleapis.com/v1beta1/.../colaboratory.googleapis.com/consumerQuotaMetrics`) returns:

| Quota Metric | Per-User Limit | Project Limit |
|---|---:|---:|
| `colaboratory.googleapis.com/create_runtime_requests` | **`2 / min`** | `20 / min` |
| `colaboratory.googleapis.com/execute_code_requests` | `6 / min` | `200 / min` |
| `colaboratory.googleapis.com/session_requests` | `18 / min` | `200 / min` |

Notice this is **not** 2 requests/min per GPU model — it is **2 requests/min total across all accelerators combined**. Attempting to check `H100`, `G4`, `A100`, and `L4` concurrently immediately returns `HTTP 429 Quota exceeded for quota metric 'Create Runtime requests'`.

> *"Why not just create one GCP project per experiment and get 2/min per project?"*
> Because `colaboratory.googleapis.com` runs under Google Cloud / Google APIs Terms of Service, which explicitly prohibit using multiple projects *"in a manner intended to circumvent usage limits or quotas"* — without cleanly defining where one legitimate "project" ends and another begins. If you're willing to risk an automated ToS flag and argue your case with a support bot just to poll for the H100 you already paid for, *I guess you could call that a viable strategy* — I'm not willing to risk the ban. This audit deliberately stays strictly inside **1 project, `< 2 req/min`, and `0` HTTP 429s**.

### Flaw 2: No Read-Only Availability Endpoint & No Ordered Preference List
- `GET /tun/m/ccu-info` returns `eligibleGpus` (account entitlement), **never live stock or wait estimates**.
- `POST /v1beta/runtimes` accepts only a **single scalar `accelerator`** — you cannot submit `["H100", "G4", "A100"]` in order of preference.
- Every miss blocks inside Google's backend for **`~31.9 seconds`** before failing with `NO_RUNTIMES: CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded`.

**Why "just use an A100 or G4 instead" fails mathematically:**
With a global `2/min` cap and `~31.9s` blocking miss, checking $K$ acceptable GPU models sequentially forces a **$35 \cdot K$ second sweep** and leaves you blind to your preferred GPU for fraction **$(K - 1) / K$** of the time:
- $K = 1$ (`H100` only): `35s` cycle, `0%` wasted quota.
- $K = 3$ (`H100`, `G4`, `A100`): `105s` blind window per card, **`67%`** of quota spent probing non-target cards.
- $K = 4$ (`H100`, `G4`, `A100`, `L4`): `140s` blind window per card, **`75%`** blind time.

Instead of letting a paying customer declare acceptable hardware in one call, the API forces you to play **whack-a-mole at a GPU casino**.

### Flaw 3: Official `google-colab-cli` v0.8.1 Still Routes `assign()` to the Broken Legacy Tunnel
Inspecting Google's own official `google-colab-cli` (`v0.8.1`, latest as of Dec 2026):
- Even when passing `--public-api`, `Client.assign()` is not wired to `POST colaboratory.googleapis.com/v1beta/runtimes` — it still calls legacy `POST colab.research.google.com/tun/m/assign`, which hits a hard ~30.3s reverse-proxy `HTTP 503` on heavy GPUs.
- Even using `colaboratory.googleapis.com/v1beta/runtimes` directly requires discovering an undocumented GCP quota project header (`X-Goog-User-Project`) and manually enabling `colaboratory.googleapis.com` in Google Cloud Console.

### Flaw 4: No Server-Side FIFO Queue → Rational Idle-Card Hoarding

![Whack-a-Mole Penalty and Hoarding Equilibrium](charts/queueing_hoarding_math.svg)

Combine three policies Google ships simultaneously:
1. **Expiring Compute Units:** Every monthly grant (`2,000 CUs/month` on Google AI Ultra; `200 CUs/month` on Pro) expires strictly **90 days** after issuance (non-refundable).
2. **Up to 24-hour background execution** once a runtime is attached.
3. **Zero server-side wait queue:** Releasing a GPU throws you back into the `2 req/min` polling lottery with no place in line and no ETA.

**Game-theoretic consequence (Nash equilibrium):**
- For any subscriber whose monthly CUs would otherwise expire at day 90, the **marginal dollar cost of keeping an H100 pinned & idle between experiments is `$0.00`**.
- Releasing a GPU between runs incurs an expected re-acquisition penalty of hours of `NO_RUNTIMES`.
- Therefore, **holding an acquired GPU warm and idle up to the 24h cap strictly dominates releasing it**.
- By Little's Law on a global pool of $C$ GPUs held for mean duration $H$ with $N_{\text{wait}}$ contenders:
  $$\lambda_{\text{free}} = \frac{C}{H}, \qquad \mathbb{E}[\text{Wait}] \approx H \cdot \frac{N_{\text{wait}}}{C}$$
- Pushing mean hold time $H$ from **2 hours** (honest job duration) to **16 hours** (rational hoarding) **cuts fleet turnover by 8×** and **multiplies everyone's wait time by 8×** — which in turn pushes *even more* users to hoard cards and run automated pollers.

---

## 3. The Expiring Compute-Unit Math & Widespread Community Reports

Google does not publish an official static CU/hr rate table for consumer Colab GPUs (itself a transparency gap — live burn rate is only exposed after a GPU is running). At community-observed H100 burn rates of **~12–18 CU/hr**:
- **2,000 CUs/month** (Google AI Ultra) requires burning **`111–167 H100 hours/month`** = **`3.7–5.6 H100 hours EVERY single day`** just to avoid forfeiting paid units to the 90-day cliff.
- Across the customer base, interactive humans who click "Connect" once in a browser lose virtually 100% of freeing slots to continuous pollers and 24h hoarders — turning a headline `$200+/mo` subscription benefit into high-breakage expiring credits.
- **This is not an isolated account issue:** On Google's own `googlecolab/colabtools` tracker (e.g., Issue `#6377`, *"Why am I unable to connect to a runtime?"*) and `r/GoogleColab`, Colab Pro, Pro+, and Google AI Ultra subscribers widely report holding hundreds or thousands of unused Compute Units while being locked out by `"Allocating runtime"` hangs, `"Cannot connect to GPU backend"`, and `NO_RUNTIMES` errors — a bottleneck widely linked to bundling `200`–`2,000` monthly CUs into Google AI Pro/Ultra plans without scaling high-end GPU capacity to match.
- **Compute Unit Balance & Spend Tracking (`data/cu_ledger.jsonl`):** Every 15 minutes, our repo logs sanitized `balance_cu`, `rate_cu_per_hr`, and `active_assignments` snapshots so readers can track exact CU accumulation vs real H100 spend over time (and verify the exact live H100 CU/hr burn rate if/when an H100 is assigned).

![Account Compute Units Balance and Live Burn Rate](charts/cu_balance_trend.svg)

---

## 4. What Fixing This Actually Takes (4 Standard Cloud Primitives)

None of this requires inventing new infrastructure — Google Cloud already runs these patterns across Borg, Vertex AI, and GKE:

1. **A real server-side FIFO queue:** `POST /v1beta/runtimes` returns `state: QUEUED` with `queuePosition` and `estimatedWait`. Eliminates both polling storms and idle-card hoarding overnight.
2. **Ordered preference lists:** Accept `acceleratorPreferences: ["H100", "G4", "A100"]` in a single request so users stop playing GPU-casino whack-a-mole under a `2/min` cap.
3. **A read-only availability / wait-time endpoint:** `GET /v1beta/availability` returning live pool status or median wait per accelerator (0 quota burn, honest visibility).
4. **Fair Compute Unit expiration:** Pause/extend the 90-day expiry clock during prolonged `NO_RUNTIMES` periods on entitled tiers, or allow conversion into GCP/Vertex credits.

---

## 5. Methodology & Limitations

- **Live ongoing dataset:** This repository auto-refreshes every **15 minutes** as our poller continues across time zones (EU morning → EU afternoon → US workday → Asia evening), so readers can verify whether availability improves off-peak or stays saturated.
- **Single-account measurement:** Data is from one paid Google AI Ultra account (`eligibleGpus: ["H100", "G4", "A100", "L4", "T4"]`, `2,783.64` CUs available, zero active GPU assignments while polling). Enterprise/Vertex AI Colab Enterprise runs on separate GCP capacity and is outside the scope of this consumer Colab Compute Units audit.
- **Good-faith usage (zero hoarding):** Once an H100 is acquired, our runner executes our real queued ML training/evaluation experiments continuously (up to a full productive workload) and unconditionally releases the runtime (`DELETE /v1beta/runtimes/...`) inside a `finally:` block after at most a **15-minute grace window** for queueing the next legitimate job — zero idle hoarding, zero fake keepalive scripts, strictly single-project `< 2 req/min`.
- **Zero self-inflicted rate limits:** Every attempt in `data/availability_log.jsonl` is paced at `35.0s` (~1.71 req/min vs Google's `2/min/user` cap), verified by `0` HTTP `429` responses in the continuous series.
- **Exact hardware spec verified:** `{"variant": "VARIANT_GPU", "accelerator": "H100", "shape": "SHAPE_STANDARD"}` (`SHAPE_HIGHMEM` returns `400 INVALID_RUNTIME_SPEC`).
- **Burn-rate transparency:** Google does not publish an official static CU/hr table for H100; the `12–18 CU/hr` figure reflects community measurements and will be updated with a direct live `ccu-info` measurement (`consumptionRateHourly`) the moment an H100 runtime is successfully assigned.

---

## Reproducing This Audit

```bash
python3 scripts/analyze.py
```

Outputs `data/summary.json`, `charts/h100_availability_timeline.svg`, and `charts/queueing_hoarding_math.svg` directly from `data/availability_log.jsonl`.
