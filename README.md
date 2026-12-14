# The Google Colab GPU Casino: An Empirical Audit of Paid H100 Availability, `2 req/min` Quotas, and Why Expiring Compute Units Incentivize Idle Card Hoarding

*Note: This report and study was generated with Google Gemini Neon.*

> **TL;DR:** Google bundles **2,000 Compute Units/month** into Google AI Ultra (strict **90-day rolling expiration**, 6,000 CU max stack, non-refundable). Yet Google's official Colab REST API (`colaboratory.googleapis.com/v1beta/runtimes`) enforces a **global `2 requests/minute/user` cap across all GPU types combined**, exposes **no read-only availability endpoint**, supports **no ordered GPU preference list**, blocks server-side for **~31.9 seconds on every miss**, and provides **no server-side FIFO queue**. The predictable queueing-theory result: rational users hoard GPUs once acquired, fleet turnover collapses, and paying subscribers cannot spend their expiring compute without running continuous automated pollers.

All raw sanitized telemetry (`data/availability_log.jsonl`), verbatim sanitized API captures (`evidence/api_captures.md`), and analysis/chart scripts (`scripts/analyze.py`) are included in this repository so every figure can be independently reproduced.

---

## 1. Live Empirical Measurement (`colaboratory.googleapis.com/v1beta/runtimes`)

Using a paid Google AI Ultra account with **2,783.64 Compute Units** and confirmed entitlement `eligibleGpus: ["H100", "G4", "A100", "L4", "T4"]`, we logged continuous programmatic allocation attempts against Google's official async REST API (`POST https://colaboratory.googleapis.com/v1beta/runtimes`, `runtimeSpec: {variant: VARIANT_GPU, accelerator: H100, shape: SHAPE_STANDARD}`), paced cleanly at **35.0s intervals** (~1.71 req/min, safely below Google's `2/min` quota ceiling to guarantee zero self-inflicted rate limits):

> **Bona Fide ML Workload (Not Synthetic Probing):** This runner is **not** a synthetic load test or empty availability pinger. Every `POST /v1beta/runtimes` request is attached to a real, pre-staged open-weight ML training and evaluation queue (35B MoE QLoRA fine-tuning, held-out & public benchmark evaluation, and a 4-arm 4B architecture ablation) that executes automatically the instant an H100 is assigned, backs up outputs, and unconditionally releases the runtime (`DELETE /v1beta/runtimes/...`) after at most a 15-minute grace window for queueing any follow-up work. The telemetry in this repo is simply the exact empirical log of trying in good faith to acquire an H100 for real work.

<!-- live-stats:start -->
| Metric | Measured Value |
|---|---|
| **Observation Window (UTC)** | `2026-12-07T06:37:30Z` → `2026-12-14T12:20:53Z` (**10423.4 min** / 173.72 hr) |
| **Clean `v1beta/runtimes` H100 Attempts** | **`15/14476` acquired (`0.10%`)** |
| **HTTP 429 Rate-Limit Errors** | **`0`** (paced cleanly at `35.0s` under Google's `2/min/user` cap) |
| **Mean Server-Side Timeout on Miss** | **`31.97s`** (`min 3.54s`, `max 470.86s`) |
| **Exact Upper Bound on Per-Attempt `p`** | `<= 0.160%` (95% CI) / `<= 0.185%` (99% CI) (exact binomial Clopper-Pearson upper bound for `k=15, n=14476`) |
| **Time to First H100** | `2755.5 min` |
<!-- live-stats:end -->

![Colab H100 Pure-API Availability Timeline](charts/h100_availability_timeline.svg)

*(Separately, prior to enabling the `v1beta` REST API, 4 attempts via Google's official `google-colab-cli` v0.8.1 legacy tunnel `/tun/m/assign` also returned `HTTP 503` at ~30.3s, and a 4-GPU simultaneous probe at 07:27 CET returned `NO_RUNTIMES` across `H100`, `G4`, `A100`, and `L4`, while immediately triggering `HTTP 429` on the 4th card.)*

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

Notice this is **not** 2 requests/min per GPU model; it is **2 requests/min total across all accelerators combined**. Attempting to check `H100`, `G4`, `A100`, and `L4` concurrently immediately returns `HTTP 429 Quota exceeded for quota metric 'Create Runtime requests'`.

> *"Why not just create one GCP project per experiment and get 2/min per project?"*
> Because `colaboratory.googleapis.com` runs under Google Cloud / Google APIs Terms of Service, which explicitly prohibit using multiple projects *"in a manner intended to circumvent usage limits or quotas"*, without cleanly defining where one legitimate "project" ends and another begins. If you're willing to risk an automated ToS flag and argue your case with a support bot just to poll for the H100 you already paid for, *I guess you could call that a viable strategy*. I'm not willing to risk the ban. This audit deliberately stays strictly inside **1 project, `< 2 req/min`, and `0` HTTP 429s**.

### Flaw 2: No Read-Only Availability Endpoint & No Ordered Preference List
- `GET /tun/m/ccu-info` returns `eligibleGpus` (account entitlement), **never live stock or wait estimates**.
- `POST /v1beta/runtimes` accepts only a **single scalar `accelerator`**: you cannot submit `["H100", "G4", "A100"]` in order of preference.
- Every miss blocks inside Google's backend for **`~31.9 seconds`** before failing with `NO_RUNTIMES: CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded`.

**Why "just use an A100 or G4 instead" fails mathematically:**
With a global `2/min` cap and `~31.9s` blocking miss, checking $K$ acceptable GPU models sequentially forces a **$35 \cdot K$ second sweep** and leaves you blind to your preferred GPU for fraction **$(K - 1) / K$** of the time:
- $K = 1$ (`H100` only): `35s` cycle, `0%` wasted quota.
- $K = 3$ (`H100`, `G4`, `A100`): `105s` blind window per card, **`67%`** of quota spent probing non-target cards.
- $K = 4$ (`H100`, `G4`, `A100`, `L4`): `140s` blind window per card, **`75%`** blind time.

Instead of letting a paying customer declare acceptable hardware in one call, the API forces you to play **whack-a-mole at a GPU casino**.

### Flaw 3: Official `google-colab-cli` v0.8.1 Still Routes `assign()` to the Broken Legacy Tunnel
Inspecting Google's own official `google-colab-cli` (`v0.8.1`, latest as of Dec 2026):
- Even when passing `--public-api`, `Client.assign()` is not wired to `POST colaboratory.googleapis.com/v1beta/runtimes`; it still calls legacy `POST colab.research.google.com/tun/m/assign`, which hits a hard ~30.3s reverse-proxy `HTTP 503` on heavy GPUs.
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
- Pushing mean hold time $H$ from **2 hours** (honest job duration) to **16 hours** (rational hoarding) **cuts fleet turnover by 8×** and **multiplies everyone's wait time by 8×**, which in turn pushes *even more* users to hoard cards and run automated pollers.

---

## 3. Top-Tier Ceiling, Unbundled Retail Value & 90-Day Expiration Economics

### Literally No Upgrade Left: Google AI Ultra 20x (`€219.99/month`)
A common reaction to Colab GPU scarcity is *"maybe you're on a free or lower-priority tier."* This audit is run on **the highest consumer plan Google sells**: **Google AI Ultra (20x, 30 TB, `€219.99/month`)**. There is no higher priority add-on or consumer tier to upgrade into; every option on the Google One membership page is **`Downgrade`**:

![Google One Plan Page Showing Only Downgrade Options Below Google AI Ultra 20x](evidence/google_ai_ultra_plan_ceiling.png)

### What 2,000 Expiring Compute Units/Month Costs at Google's Own Retail Rates
When you unbundle the `2,000 CUs/month` allowance using Google's own published standalone Colab pricing (`colab.research.google.com/signup`), the Colab allocation represents a huge portion of the subscription's total retail value:

| Standalone Google Colab Benchmark | Published US Price | Effective Rate | Implied Retail Value of `2,000 CUs/mo` | Annualized Value |
|---|---|---:|---:|---:|
| **Colab Pay As You Go** | `$9.99 / 100 CUs` (`$49.99 / 500 CUs`) | `$0.100 / CU` | **`$199.96 / month`** | **`$2,399.52 / year`** |
| **Standalone Colab Pro+** | `$49.99 / mo` (`500–600 CUs/mo`) | `$0.083–$0.100 / CU` | **`$166.63–$199.96 / month`** | **`$1,999.60–$2,399.52 / year`** |

- **Current unspendable balance (`2,783.61 CUs`):** `~$232–$278` of standalone Colab compute sitting idle on the account while `colaboratory.googleapis.com/v1beta/runtimes` returns `NO_RUNTIMES`.
- **90-day use-it-or-lose-it cliff:** Once a subscriber reaches the 90-day steady state, every month that H100 capacity remains effectively unallocatable means **`~$167–$200/month` of paid retail compute value silently evaporates**, even though the subscriber is actively attempting to spend it on legitimate workloads.
- **Implied burn rate vs. availability:** Google does not publish an official static CU/hr rate table for consumer Colab GPUs (itself a transparency gap, as live burn rate is only exposed after a GPU is running). At community-observed H100 burn rates of **~12–18 CU/hr**, burning **2,000 CUs/month** requires **`111–167 H100 hours/month`** = **`3.7–5.6 H100 hours EVERY single day`** just to avoid forfeiting paid units to expiration.
- **Not an isolated account issue:** On Google's own `googlecolab/colabtools` tracker (e.g., Issue `#6377`, *"Why am I unable to connect to a runtime?"*) and `r/GoogleColab`, Colab Pro, Pro+, and Google AI Ultra subscribers widely report holding hundreds or thousands of unused Compute Units while being locked out by `"Allocating runtime"` hangs, `"Cannot connect to GPU backend"`, and `NO_RUNTIMES` errors, a bottleneck widely linked to bundling `200`–`2,000` monthly CUs into Google AI Pro/Ultra plans without scaling high-end GPU capacity to match.
- **Compute Unit Balance & Spend Tracking (`data/cu_ledger.jsonl`):** Every 15 minutes, our repo logs sanitized `balance_cu`, `rate_cu_per_hr`, and `active_assignments` snapshots so readers can track exact CU accumulation vs real H100 spend over time (and verify the exact live H100 CU/hr burn rate if/when an H100 is assigned).

![Account Compute Units Balance and Live Burn Rate](charts/cu_balance_trend.svg)

---

## 4. Pool-Sizing Arithmetic & Consumer-Protection Feasibility Test

> **Important Note (Not Legal Advice):** Legal determinations belong strictly to courts and consumer-protection regulators. This section does **not** make a legal ruling. Instead, it defines the **exact, reproducible statistical test** for the underlying factual question: *whether a paying Google AI Ultra subscriber can reasonably spend their expiring `2,000 CUs/month` H100 allowance before Google's 90-day forfeiture clock expires.*

### Why *"Resources Are Not Guaranteed"* ≠ *"Functionally Unobtainable"*
- **Pool sizing is a business decision, not an act of nature.** Google Cloud actively sells NVIDIA H100 instances (`a3-highgpu-1g`) on-demand out of its separate Compute Engine / Vertex AI enterprise pool, while consumer Colab's multi-tenant pool is sized independently by Google.
- **The unforgiving capacity identity:** One physical H100 has **720 hours in a month**. To allow Google AI Ultra subscribers to consume even **half** of their `2,000 CU/month` grant on H100s (~67–83 H100-hours/month at ~12–15 CU/hr) before the 90-day cliff, the consumer pool mathematically requires roughly **1 dedicated H100 per ~9–11 active Ultra subscribers**. If the consumer pool is provisioned far below that ratio while retaining a **strict 90-day expiration cliff** and **no queue**, breakage (forfeited paid Compute Units) becomes a mathematical certainty for the subscriber base.
- **Relevant consumer-protection frameworks (especially in the EU, where this account is billed `€219.99/month`):**
  - **EU Unfair Commercial Practices Directive (`2005/29/EC`, Annex I "Bait Advertising" & Art. 6–7):** Advertising a headline capability without reasonable grounds to believe supply can meet foreseeable demand, and without pre-purchase disclosure, is treated as a misleading commercial practice.
  - **EU Digital Content & Digital Services Directive (`EU 2019/770`, Art. 8, Objective Conformity) & Unfair Contract Terms Directive (`93/13/EEC`):** A paid digital service must deliver the functionality a consumer reasonably expects given the marketing and price; boilerplate fine-print disclaimers (*"resources are not guaranteed"*, *"dynamic usage limits"*) cannot legally nullify the core advertised benefit while recurring fees and 90-day credit expirations continue.
  - **US FTC Act Section 5:** Follows the parallel rule that fine-print disclaimers cannot cure a deceptive net impression.

### Can This Experiment Test Spendability With Tight Statistical Confidence?
**Yes.** Because every attempt is a clean, rate-limit-free (`0` HTTP 429) probe of Google's official `v1beta/runtimes` endpoint, exact Clopper-Pearson binomial confidence bounds tell us, at **95% and 99% confidence**, the maximum plausible per-attempt hit rate $p$ and what that implies for **both** a 24/7 automated poller and a **normal human subscriber** clicking "Connect" 10 times/day (who cannot reasonably be expected to run a 30-day REST API daemon just to use a consumer subscription):

![Statistical Evidence Countdown to Clopper-Pearson Confidence Thresholds](charts/confidence_countdown.svg)

<!-- conformity-stats:start -->
#### Live Derived Feasibility Bounds (95% Confidence, `k=15, n=14476`)

| Empirical Spendability Metric | Live 95% Bound |
|---|---|
| **Max Per-Attempt H100 Hit Rate `p`** | **`<= 0.160%`** (99% CI: `<= 0.185%`) |
| **Min Expected Wait (24/7 Automated API Poller)** | **`>= 6.10 hours`** per H100 |
| **Max 1-Day Hit Prob (Human, 10 manual clicks/day)** | **`<= 1.58%`** |
| **Max 90-Day Hit Prob (Human, 10 clicks/day before CU expiry)** | **`<= 76.23%`** |
| **Min Median Calendar Wait for 1st H100 (Human, 10 clicks/day)** | **`>= 43.4 days`** |
| **Global 6-Hour UTC Quadrants Fully Covered (`>=550` probes each)** | **`4/4`** |

#### Pre-Registered Statistical Evidence Milestones (30-Day Continuous Run)

| Horizon (`k=0`) | Exact 95% Upper Bound `p` | Implied Human (10 clicks/day) Reality | Status |
|---|---:|---|---|
| **2 hours** (`~206` probes) | `<= 1.44%` | `<= 13.5%` chance/day; median wait `>= 4.8 days` | H100 acquired (`15/14476`, evaluate empirical rate) |
| **6 hours** (`~617` probes) | `<= 0.48%` | `<= 4.7%` chance/day; median wait `>= 14.3 days` | H100 acquired (`15/14476`, evaluate empirical rate) |
| **24 hours** (`~2,469` probes, **4/4 UTC quadrants**) | `<= 0.121%` | **Full global cycle:** median human wait **`>= 57 days`** (>63% of 90-day CU expiry!) | H100 acquired (`15/14476`, evaluate empirical rate) |
| **72 hours** (`~7,406` probes, 3 global days) | `<= 0.040%` | Even 24/7 poller wait **`>= 24h`**; human **`<= 30.5%`** chance in entire 90-day window | H100 acquired (`15/14476`, evaluate empirical rate) |
| **7 days** (`~17,280` probes, weekday + weekend) | `<= 0.017%` | 24/7 poller wait **`>= 56h`**; human **`<= 14.4%`** chance before all CUs expire | H100 acquired (`15/14476`, evaluate empirical rate) |

#### Global Timezone Coverage (Eliminating Peak-Hour Bias)

| UTC Window | Acquired / Probes | Status |
|---|---:|---|
| `00-06 UTC (US Eve / Asia AM)` | `7/3270` | **Covered** (full 6h window) |
| `06-12 UTC (EU AM / Asia PM)` | `3/3641` | **Covered** (full 6h window) |
| `12-18 UTC (EU PM / US AM)` | `3/3896` | **Covered** (full 6h window) |
| `18-24 UTC (US PM / EU Night)` | `2/3669` | **Covered** (full 6h window) |
<!-- conformity-stats:end -->

---

## 5. What Fixing This Actually Takes (4 Standard Cloud Primitives)

None of this requires inventing new infrastructure. Google Cloud already runs these patterns across Borg, Vertex AI, and GKE:

1. **A real server-side FIFO queue:** `POST /v1beta/runtimes` returns `state: QUEUED` with `queuePosition` and `estimatedWait`. Eliminates both polling storms and idle-card hoarding overnight.
2. **Ordered preference lists:** Accept `acceleratorPreferences: ["H100", "G4", "A100"]` in a single request so users stop playing GPU-casino whack-a-mole under a `2/min` cap.
3. **A read-only availability / wait-time endpoint:** `GET /v1beta/availability` returning live pool status or median wait per accelerator (0 quota burn, honest visibility).
4. **Fair Compute Unit expiration:** Pause/extend the 90-day expiry clock during prolonged `NO_RUNTIMES` periods on entitled tiers, or allow conversion into GCP/Vertex credits.

---

## 6. Methodology & Limitations

- **30-day live ongoing dataset:** This repository auto-refreshes every **15 minutes** as our poller runs continuously on a **30-day horizon (`--max-wait-s 2592000`)** across all four global 6-hour UTC quadrants (EU morning/afternoon/night, US East/West peak & off-peak, Asia peak & off-peak, weekdays & weekends), eliminating peak-hour selection bias.
- **Single-account measurement:** Data is from one paid Google AI Ultra account (`eligibleGpus: ["H100", "G4", "A100", "L4", "T4"]`, `2,783.64` CUs available, zero active GPU assignments while polling). Enterprise/Vertex AI Colab Enterprise runs on separate GCP capacity and is outside the scope of this consumer Colab Compute Units audit.
- **Bona fide workload & good-faith usage (zero synthetic probing, zero hoarding):** Every allocation request is made to run a genuine, pre-staged ML training/evaluation workload (not synthetic probing or stress-testing). Once an H100 is acquired, our runner immediately executes our real queued experiments continuously and unconditionally releases the runtime (`DELETE /v1beta/runtimes/...`) inside a `finally:` block after at most a **15-minute grace window** for queueing the next legitimate job, with zero idle hoarding, zero fake keepalive scripts, and strictly single-project `< 2 req/min`.
- **Zero self-inflicted rate limits:** Every attempt in `data/availability_log.jsonl` is paced at `35.0s` (~1.71 req/min vs Google's `2/min/user` cap), verified by `0` HTTP `429` responses in the continuous series.
- **Exact hardware spec verified:** `{"variant": "VARIANT_GPU", "accelerator": "H100", "shape": "SHAPE_STANDARD"}` (`SHAPE_HIGHMEM` returns `400 INVALID_RUNTIME_SPEC`).
- **Burn-rate transparency:** Google does not publish an official static CU/hr table for H100; the `12–18 CU/hr` figure reflects community measurements and will be updated with a direct live `ccu-info` measurement (`consumptionRateHourly`) the moment an H100 runtime is successfully assigned.

---

## Reproducing This Audit

```bash
python3 scripts/analyze.py
```

Outputs `data/summary.json`, `charts/h100_availability_timeline.svg`, `charts/queueing_hoarding_math.svg`, `charts/cu_balance_trend.svg`, and `charts/confidence_countdown.svg` directly from `data/availability_log.jsonl` and `data/cu_ledger.jsonl`.
