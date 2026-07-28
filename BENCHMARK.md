# Benchmark

Measured performance of the deployed RunPod serverless endpoint.

- 2026-07-28: latency, throughput, and concurrency on the RTX 4090
  (`make benchmark`, `scripts/benchmark.py`)
- 2026-07-29: GPU tier shootout (`scripts/benchmark_gpus.py`) and
  provisioning/deprovisioning lifecycle (`scripts/benchmark_lifecycle.py`).
  Production switched to the 16 GB tier (RTX A4000 first) as a result.

## Setup

| Item | Value |
|---|---|
| Model | Qwen/Qwen3.5-0.8B, bf16, baked into the image |
| Image | `sha-394d64e` (about 12 GB) |
| GPU | NVIDIA GeForce RTX 4090 (RTX 3090 fallback configured) |
| Endpoint config | workersMin 0, workersMax 1, idleTimeout 30 s, FlashBoot on, QUEUE_DELAY scaler at 4 s |
| Price | $1.10/hr flex ($0.000306/s) while a worker is up |
| Decoding | Greedy (temperature 0), so repeated rounds are identical |
| Client | Home network over HTTPS; client wall time includes network and API polling |
| Comparison model | Qwen/Qwen2.5-0.5B-Instruct, measured earlier the same day on the same endpoint config |

## Metric definitions

- **delayTime**: reported by RunPod, in ms. Queue wait plus worker spin-up. The API does not expose the split.
- **executionTime**: reported by RunPod, in ms. Handler runtime for the job.
- **gen_s**: measured inside the handler. Wall time of `model.generate` only.
- **Throughput**: output tokens divided by gen_s.
- **TTFT proxy**: executionTime of a 1-token job. The handler does not stream, so true time-to-first-token is not observable; a 1-token job (prefill plus one decode step) is the closest measurable equivalent.
- **Client wall**: end-to-end time at the client, including network and polling.

Medians over n rounds unless stated. Raw rows land in `bench_results.jsonl`.

## Cold starts

Every scale-from-zero event observed during the session, in order:

| Delay | Context |
|---|---|
| 13.0 s | First request after endpoint creation |
| 139.3 s | Resume after idle scale-down |
| 141.8 s | Resume after an endpoint config update |
| 5.4 s | Resume shortly after a scale-down |
| 160.8 s | Benchmark run 1, cold round |
| 183.5 s | Benchmark run 1, cold round |
| 269.0 s | Benchmark run 1, cold round |
| 581.2 s | First request on a new image (fresh worker, full image pull) |
| 0.14 s | Benchmark run 2, worker still cached, effectively warm |
| 997.1 s | Benchmark run 2, cold round, GPU contention on the host |
| 612.2 s | Benchmark run 2, cold round |

Takeaways:

- The distribution is extreme: 0.1 s to 16.6 min. Do not plan around an average.
- The common resume case on this GPU pool is 2 to 5 minutes, not the
  sub-second FlashBoot number RunPod markets. Best case (worker still cached
  and GPU free) is sub-second to seconds.
- A new image tag forces a full pull on the worker host; first request after
  a deploy took 9.7 min.
- Execution time is unaffected: once the worker is up, cold-round jobs run at
  normal speed. The penalty is entirely in delayTime.
- Mitigations, in order of cost: keep requests inside the 30 s idle window;
  add GPU fallbacks (done); raise `IDLE_TIMEOUT`; set `WORKERS_MIN=1`
  (removes cold starts entirely at $26.40/day for this GPU at flex rates,
  cheaper with active-worker pricing).

## Warm latency, Qwen3.5-0.8B

| Config | n | delayTime (ms) | executionTime (ms) | Throughput (tok/s) | Client wall (s) |
|---|---|---|---|---|---|
| Short prompt (27 tok), 64 tok out | 5 | 583 | 1852 | 36.3 | 2.9 |
| Short prompt (27 tok), 256 tok out | 5 | 625 | 6813 | 38.0 | 7.9 |
| Long prompt (621 tok), 64 tok out | 3 | 589 | 1949 | 35.1 | 3.1 |
| 1 token out (TTFT proxy) | 5 | 413 | 227 | n/a | 1.2 |

- Warm server-side TTFT proxy is 227 ms. A client sees about 1.2 s
  end to end for a minimal request; roughly 0.5 s of that is RunPod API
  overhead (delayTime floor plus HTTP).
- Decode throughput is steady at 35 to 38 tok/s regardless of output length.
- Prefill is cheap: 594 extra input tokens added about 100 ms
  (roughly 6k tok/s prefill).
- Cost per warm 64-token request: about $0.0006 of busy time, plus the shared
  30 s idle window ($0.009) whenever the worker winds down afterward.

## Model comparison, warm short prompt, 64 tokens out

| Model | Params | executionTime (ms) | Decode tok/s | TTFT proxy (ms) |
|---|---|---|---|---|
| Qwen2.5-0.5B-Instruct | 0.5B | 764 | 60.6 | 100 |
| Qwen3.5-0.8B | 0.8B | 1852 | 36.3 | 227 |

Qwen3.5-0.8B runs at about 60% of the smaller model's speed. Part of the gap
is size, part is that the qwen3_5 architecture has an optimized attention path
requiring `flash-linear-attention` and `causal-conv1d`, which are not in the
image; transformers falls back to the plain torch implementation. Installing
those libraries needs a CUDA build toolchain in the image and was not worth it
for this model size.

## Concurrency: 4 simultaneous requests

Same short/64 job submitted 4 times at once.

| Leg | Batch wall | Per-request delayTime (ms) | Per-request executionTime (ms) | Workers used |
|---|---|---|---|---|
| workersMax=1, warm worker | 11.8 s | 819 / 3724 / 6617 / 9534 | about 1800 each | 1 |
| workersMax=3, from scale-down | 11.1 s | 138 / 3105 / 6002 / 8898 | about 1800 each | 1 |

The workersMax=3 leg is the interesting one: RunPod still ran everything on a
single worker. The queue-delay scaler considers new workers only after
requests wait longer than 4 s, and a new worker takes minutes to spin up on
this pool, so a burst of 2-second jobs always drains before extra capacity
arrives. For short jobs, raising workersMax changes nothing.

An earlier attempt to force parallel spin-up stalled for over 5 minutes with a
worker stuck initializing (image pull on a fresh host), which is consistent
with the cold start numbers above.

## Verdict: does submitting multiple requests at once save compute?

Yes, batching simultaneous submissions is the cheapest pattern, but not
because of parallelism. Billing runs per second from worker start to stop,
including model load and the post-job idle window. Queue wait before a worker
exists is not billed. Measured busy time for the 4-job batch was about 7.3 s
on one worker.

Estimated billed time for 4 short jobs, at $0.000306/s:

| Pattern | Billed worker time | Cost |
|---|---|---|
| 4 at once, one worker (measured) | 7.3 s busy + 30 s idle = 37 s | $0.011 |
| 4 back to back inside the idle window | about 12 s busy-plus-gaps + 30 s idle = 42 s | $0.013 |
| 4 spaced more than 30 s apart | 4 x (resume + 1.8 s + 30 s idle); resumes are minutes here | $0.16 or more, dominated by resumes |
| 4 across 3 parallel workers (hypothetical) | 3 spin-ups + 3 idle windows + same total busy | strictly worse than one worker |

Rules that follow from the numbers:

1. Group requests together. Simultaneous or back-to-back submissions share
   one spin-up and one idle window. Spreading the same work out multiplies
   both, and on this GPU pool a resume costs minutes.
2. Keep workersMax=1 for short jobs. Extra workers cannot help bursts that
   drain in seconds, and each extra worker that does start bills its own
   spin-up and idle time. Raise workersMax only when single jobs run long
   (minutes) or sustained demand exceeds one GPU.
3. If you need real parallelism on one worker, use the runpod SDK
   `concurrency_modifier` with an async handler instead of more workers.

## GPU tier shootout (2026-07-29)

Question: with workersMin=0, which GPU tier gives the best cold TTFT, given
that waiting for a GPU is the bottleneck? Method: one temporary endpoint per
tier, same image and model as production, run in parallel. Per tier: 1
provisioning request on the fresh endpoint, 4 scale-to-zero cold rounds, 3
warm rounds, 3 one-token rounds. Requests waiting past 15 minutes were
cancelled and counted as timeouts.

| Tier | Price | GPU allocated | First worker | Cold delays (s) | Warm exec (64 tok) | TTFT proxy | Decode | Timeouts |
|---|---|---|---|---|---|---|---|---|
| 16 GB (A4000, A4500, RTX 4000/2000 Ada) | $0.58/hr | RTX A4000 | 69 s | 1.2 / 1.2 / 38.9 / 77.3 | 2501 ms | 420 ms | 28.5 tok/s | 0 |
| 24 GB (L4, A5000, 3090, MIG) | $0.69/hr | PRO 6000 MIG 1g.24gb | over 15 min | 3.8 / 5.9 / 26.9 | 1621 ms | 312 ms | 45.4 tok/s | 1 |
| PRO 24 GB (4090) | $1.10/hr | RTX 4090 | over 15 min | 1.3 / 150.1 / 825.1 | 2461 ms | 335 ms | 27.4 tok/s | 2 |

Findings:

- The 16 GB tier was the only one to provision a fresh endpoint quickly
  (69 s including the 12 GB image pull) and the only one with zero timeouts.
  It finished its entire test suite before either 24 GB tier completed a
  single request.
- The 24 GB tier allocated a MIG slice of an RTX PRO 6000 Blackwell (the
  "MIG 24GB" entry in the console tier list). Once established it was the
  fastest at execution (45 tok/s, 60% faster than both others) with tight
  cold resumes. Its first provision was the tier's weakness.
- The 4090 tier was the most expensive, timed out twice, produced an
  825 s cold round, and showed no execution advantage at this model size.
  4090 execution also varies by host: 36 tok/s on 2026-07-28, 27 tok/s on
  this host.
- Verdict for this workload: 16 GB tier as default (cheapest, most reliable
  to acquire, adequate speed). The 24 GB MIG tier is the speed upgrade once
  the first provision is paid. The 4090 tier is not justified for
  scale-to-zero use at this model size.

## Provisioning and deprovisioning lifecycle, 16 GB tier (2026-07-29)

20 rounds per experiment on the production endpoint (A4000), each round a
different prompt. Two traffic patterns:

**A. Requests 5 to 10 seconds apart** (next request sent as soon as the
worker left the running state): 20/20 completed, no timeouts.

| Metric | Value |
|---|---|
| Provision delay min / median / p90 / max | 0.1 s / 0.2 s / 3.9 s / 103.4 s |
| Time from job completion to leaving running state | 0.6 s median |
| Workers used across 20 rounds | 1 (same cached A4000 every time) |

Requests that arrive inside the idle window are effectively warm: median
provisioning is 200 ms. This is the strongest argument for grouping traffic.

**B. True scale-from-zero** (harness waits out the idle window plus 45 s
after each scale-down; stopped by decision after 7 rounds, all completed,
no timeouts):

| Metric | Value |
|---|---|
| Provision delay, sorted | 2.2 / 79.5 / 93.4 / 96.6 / 144.4 / 194.4 / 777.7 s |
| Provision delay, median | 96.6 s |
| Deprovision (job completion to no active worker) | 0.4 to 56.8 s, median 49.8 s, dominated by the 30 s idle window |
| Workers used | 1 (same cached A4000 every time) |

A genuinely cold request on this tier typically costs 1.5 to 3.5 minutes of
waiting, with a fat tail: one round resumed in 2 s and one took 13 min. That
is better than every 24 GB observation on the same days, but far from the
sub-second FlashBoot marketing number, and the tail exists on every tier.
Note the asymmetry between the two patterns: the platform reports a
resumed-then-idled worker as non-running within a second, while a fully cold
worker stays active through its idle window. Billing follows the idle window
in both cases.

## Caveats

- Single client location, small n (3 to 5 per config), one day of
  measurements. Cold start variance in particular is driven by RunPod pool
  conditions and will differ by time and region.
- delayTime mixes unbilled queue wait and billed start-up; RunPod does not
  expose the split, so billed-time estimates for cold paths are upper bounds.
- The endpoint billing API (`/v1/billing/endpoints`) returned no rows during
  the session; cost figures are computed from the flex rate, not invoices.
- Lifecycle experiment B was stopped after 7 of the planned 20 rounds; the
  variance was already characterized and each additional round cost minutes.
- Which physical GPU a multi-GPU tier allocates is up to RunPod and can
  change between provisions; rows record what was actually allocated.

## Reproduce

```bash
make benchmark                       # all phases, writes bench_results.jsonl
python3 scripts/benchmark.py --phases warm,ttft   # subset
```
