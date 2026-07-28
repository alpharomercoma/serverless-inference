# Benchmark

Measured performance of the deployed RunPod serverless endpoint. Run on
2026-07-28 with `make benchmark` (`scripts/benchmark.py`).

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

## Caveats

- Single client location, small n (3 to 5 per config), one day of
  measurements. Cold start variance in particular is driven by RunPod pool
  conditions and will differ by time and region.
- delayTime mixes unbilled queue wait and billed start-up; RunPod does not
  expose the split, so billed-time estimates for cold paths are upper bounds.
- The endpoint billing API (`/v1/billing/endpoints`) returned no rows during
  the session; cost figures are computed from the flex rate, not invoices.

## Reproduce

```bash
make benchmark                       # all phases, writes bench_results.jsonl
python3 scripts/benchmark.py --phases warm,ttft   # subset
```
