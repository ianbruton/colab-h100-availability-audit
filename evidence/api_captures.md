# Sanitized Verbatim API Evidence

All tokens, email addresses, project IDs, and internal runtime hashes have been redacted. Everything else is verbatim from Google's production APIs on **2026-12-07**.

---

## 1. Account Entitlement (`GET https://colab.research.google.com/tun/m/ccu-info`)

```json
{
  "currentBalance": 2783.6413767198537,
  "consumptionRateHourly": 0,
  "assignmentsCount": 0,
  "eligibleGpus": ["H100", "G4", "A100", "L4", "T4"],
  "eligibleTpus": ["V6E1", "V5E1"]
}
```

## 2. Exact Colab Public API Quota Limits (`serviceusage.googleapis.com`)

Endpoint:
`GET https://serviceusage.googleapis.com/v1beta1/projects/<PROJECT_ID>/services/colaboratory.googleapis.com/consumerQuotaMetrics`

```text
METRIC: Create Runtime requests (colaboratory.googleapis.com/create_runtime_requests)
  LIMIT: 1/min/{project}/{user} = 2
  LIMIT: 1/min/{project}        = 20

METRIC: Execute Code requests (colaboratory.googleapis.com/execute_code_requests)
  LIMIT: 1/min/{project}/{user} = 6
  LIMIT: 1/min/{project}        = 200

METRIC: Session requests (colaboratory.googleapis.com/session_requests)
  LIMIT: 1/min/{project}/{user} = 18
  LIMIT: 1/min/{project}        = 200
```

## 3. H100 Allocation via Official Async REST API (`colaboratory.googleapis.com`)

Request:
```http
POST https://colaboratory.googleapis.com/v1beta/runtimes
X-Goog-User-Project: <PROJECT_ID>
Content-Type: application/json

{"runtimeSpec": {"variant": "VARIANT_GPU", "accelerator": "H100", "shape": "SHAPE_STANDARD"}}
```

Poll result (`GET https://colaboratory.googleapis.com/v1/operations/<OP_ID>` after ~31.9s):
```json
{
  "name": "operations/<OP_ID>",
  "metadata": {
    "@type": "type.googleapis.com/google.colab.v1beta.CreateRuntimeMetadata",
    "runtime": "runtimes/<RUNTIME_ID>"
  },
  "done": true,
  "error": {
    "code": 9,
    "message": "CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded",
    "details": [
      {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": "NO_RUNTIMES",
        "domain": "colaboratory.googleapis.com"
      }
    ]
  }
}
```

*(Passing `SHAPE_HIGHMEM` for `H100` returns `400 INVALID_ARGUMENT / INVALID_RUNTIME_SPEC`, confirming `SHAPE_STANDARD` is the sole valid spec.)*

## 4. Multi-Card Simultaneous Check Immediately Blocked (`HTTP 429`)

Probing 4 accelerators (`G4`, `A100`, `A100-HM`, `L4`) concurrently at `2026-12-07T06:27Z`:
```text
G4      : UNAVAILABLE (32.5s): NO_RUNTIMES: CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded
A100    : UNAVAILABLE (32.5s): NO_RUNTIMES: CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded
A100-HM : UNAVAILABLE (0.8s): POST HTTP 429: "Quota exceeded for quota metric 'Create Runtime requests'..."
L4      : UNAVAILABLE (32.5s): NO_RUNTIMES: CreateAssignment: generic::resource_exhausted: assignWithRetry: after 1 retries: context deadline exceeded
```

## 5. Official `google-colab-cli` v0.8.1 Legacy Tunnel 503

Running `colab new --gpu H100` (and `--gpu G4`, `--gpu A100`):
- `GET /tun/m/assign?variant=GPU&accelerator=H100` returns `200 OK` (`{"acc":"h100", ...}`).
- `POST /tun/m/assign?variant=GPU&accelerator=H100` hangs for `30.3–30.7s` and returns a generic HTML `503 Service Unavailable`.
- Inspecting `colab_cli/client.py` confirms `assign()` does not yet route to `colaboratory.googleapis.com/v1beta/runtimes` even when `--public-api` is passed.
