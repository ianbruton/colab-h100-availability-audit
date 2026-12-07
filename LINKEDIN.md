# LinkedIn Launch Post Draft

*(Attach crisp PNG exports of `charts/confidence_countdown.svg` and/or `charts/h100_availability_timeline.svg`, plus `evidence/google_ai_ultra_plan_ceiling.png` as a carousel, and link to the GitHub repo.)*

---

When does *"resources are not guaranteed"* cross the line into *"mathematically unspendable"*?

Airlines overbook seats. Is Google doing the same with €219.99/mo expiring GPU credits, except without a queue or a refund?

I'm on the highest consumer plan Google sells (**Google AI Ultra 20x**, €219.99/month, with literally only `Downgrade` buttons left on the plan page), partly for the bundled **2,000 Google Colab Compute Units/month**. At Google's own standalone Pay-As-You-Go pricing ($49.99 / 500 CUs), that allowance alone carries **~$167–$200/month** in unbundled retail value.

Today I have **2,783 paid Compute Units** (~$232–$278 retail) sitting in my account, expiring on a strict **90-day clock**, and I couldn't get a single H100.

So I stopped guessing and instrumented my actual ML job runner (a **bona fide, rate-limit-compliant job queue** with real open-weight LoRA training & benchmark evals queued to execute the instant an H100 allocates, *not* synthetic probing) as a **30-day live statistical audit** against Google's official Colab REST API (`colaboratory.googleapis.com/v1beta/runtimes`), counting down to exact **95% & 99% Clopper-Pearson confidence thresholds** across all 4 global UTC time zones (testing the factual predicate behind EU Digital Content & Bait-Advertising consumer protections; not legal advice, just reproducible math):

1. **Global `2 req/min` cap across ALL GPUs combined.** Google's own Service Usage API confirms `create_runtime_requests` is capped at `2/min/user` total, not per GPU.
2. **No read-only availability endpoint & no preference list.** You can't ask *"give me H100, else G4, else A100"* in one call, and checking them in parallel immediately trips `HTTP 429`.
3. **~31.9-second blocking timeout on every miss.** Every failed attempt hangs server-side for ~32s before returning `NO_RUNTIMES`. Checking 3 GPU tiers sequentially leaves you blind to your preferred GPU 67% of the time.
4. **No server-side FIFO queue → rational card hoarding.** Because unused CUs expire in 90 days (making the marginal cost of keeping a GPU idle `$0`), rational users hoard GPUs up to the 24h cap once they snag one, crushing fleet turnover and starving everyone else. (In this audit, we strictly run single-project `< 2 req/min` with zero hoarding and release any acquired GPU after a max 15-minute grace window.)

<!-- linkedin-stats:start -->
**Measured so far (12.50 hours continuous, 35s cadence, 0 HTTP 429s):** **0/1286** H100s acquired (`0.0%`, exact 95% upper CI ≤ `0.23%` per attempt, mean miss timeout `31.99s`).
<!-- linkedin-stats:end -->

Google is one of the largest cloud providers on Earth. Four standard primitives fix this overnight:
- A real **server-side FIFO queue** (`QUEUED` + position/ETA)
- An **ordered GPU preference list** in one API call
- A **read-only availability endpoint**
- **Pausing the 90-day CU expiration clock** during prolonged `NO_RUNTIMES` (or converting unspendable CUs to GCP/Vertex credits)

Live data, raw sanitized API captures, queueing math, and the Clopper-Pearson countdown (auto-updating every 15 minutes on GitHub):
https://github.com/ianbruton/colab-h100-availability-audit

*(P.S. This report and study was generated with Google Gemini Neon.)*

#GoogleCloud #GoogleColab #AIInfrastructure #MLOps #GPUCompute #ConsumerRights
