# LinkedIn Launch Post Draft

*(Attach `charts/h100_availability_timeline.svg` or PNG export + link to the GitHub repo.)*

---

I upgraded to Google's top AI subscription partly for the bundled **2,000 Google Colab Compute Units/month** so I could cut down my other GPU/API bills.

Today I have **2,783 paid Compute Units** sitting in my account — expiring on a strict **90-day clock** — and I couldn't get a single H100.

So I stopped guessing and audited Google's official Colab REST API (`colaboratory.googleapis.com/v1beta/runtimes`) directly. What I found explains why the experience feels like a GPU casino:

1. **Global `2 req/min` cap across ALL GPUs combined.** Google's own Service Usage API confirms `create_runtime_requests` is capped at `2/min/user` total — not per GPU.
2. **No read-only availability endpoint & no preference list.** You can't ask *"give me H100, else G4, else A100"* in one call, and checking them in parallel immediately trips `HTTP 429`.
3. **~31.9-second blocking timeout on every miss.** Every failed attempt hangs server-side for ~32s before returning `NO_RUNTIMES`. Checking 3 GPU tiers sequentially leaves you blind to your preferred GPU 67% of the time.
4. **No server-side FIFO queue.** Because unused CUs expire in 90 days (making the marginal cost of keeping a GPU idle `$0`), rational users hoard GPUs up to the 24h cap once they snag one — crushing fleet turnover and starving everyone else.

<!-- linkedin-stats:start -->
**Measured so far (1.93 hours continuous, 35s cadence, 0 HTTP 429s):** **0/199** H100s acquired (`0.0%`, exact 95% upper CI ≤ `1.49%` per attempt, mean miss timeout `31.9s`).
<!-- linkedin-stats:end -->

Google is one of the largest cloud providers on Earth. Three standard primitives fix this overnight:
- A real **FIFO wait queue** (`QUEUED` + position/ETA)
- An **ordered GPU preference list** in one API call
- A **read-only availability endpoint** (plus pausing CU expiration during prolonged `NO_RUNTIMES`)

Full empirical dataset (`availability_log.jsonl`), sanitized API captures, queueing math, and reproducible scripts on GitHub: https://github.com/ianbruton/colab-h100-availability-audit

#GoogleCloud #GoogleColab #AIInfrastructure #MLOps #GPUCompute
