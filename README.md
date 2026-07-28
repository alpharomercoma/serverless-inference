# RunPod Serverless GPU Inference

Serve a Hugging Face model on [RunPod Serverless](https://docs.runpod.io/serverless/overview).
A request arrives, a worker spins up, runs the job, waits `IDLE_TIMEOUT`
seconds for more work, then scales back to zero. You pay per second only while
a worker is up. An idle endpoint costs nothing.

Default GPU: the 16 GB tier, RTX A4000 first (about $0.58/hr flex). Chosen on
measured evidence: in a head-to-head shootout it provisioned a worker in about
a minute while the RTX 4090 and the 24 GB tier both timed out at 15 minutes.
One line in `.env` swaps tiers for bigger models. Measured latency,
throughput, and the shootout data are in [BENCHMARK.md](BENCHMARK.md).

Design rule: **CI builds, humans release.**

```mermaid
flowchart LR
    subgraph GitHub["GitHub (holds ONLY Docker Hub creds)"]
        A[git push main / tag v*] --> B[Actions: build image]
        B --> C[(Docker Hub\nsha-&lt;commit&gt; + latest)]
    end
    subgraph Operator["Your machine (holds ONLY the RunPod API key)"]
        D[make deploy TAG=sha-...] --> E[REST API\ntemplate + endpoint]
    end
    subgraph RunPod["RunPod Serverless"]
        E --> F[Endpoint\nRTX A4000 · workersMin 0]
        C -. image pull .-> F
        G[POST /runsync] --> H[worker spins up\nruns job · idles · scales to 0]
        F --- H
    end
```

Why the split: GitHub Actions never touches RunPod. It has no RunPod
credentials to leak, and a bad workflow run can at worst push an image nobody
deploys. Promoting an image is a deliberate action from an operator machine.
RunPod templates update in place, so the endpoint ID and invoke URL stay the
same across redeploys. CI produces immutable `sha-<commit>` tags, so rollback
is `make deploy TAG=<previous-sha>`.

> Ported from Nebius Serverless AI Endpoints, which bills a dedicated GPU VM
> per uptime-second. See git history. RunPod fits sparse, bursty traffic;
> the Nebius shape fits sustained load with no cold starts.

## Repository layout

```
app/handler.py                       RunPod worker: model loads at cold start, handler per job
app/requirements.txt                 Python deps (torch comes from the CUDA base image)
app/test_input.json                  Sample job for local runs
Dockerfile                           CUDA 12.8 runtime base, default model baked in
.github/workflows/docker-publish.yml CI: build + push to Docker Hub. Nothing else.
scripts/00-verify.sh                 Check the RunPod API key works
scripts/10-deploy.sh                 Create or update template + endpoint (stable URL)
scripts/20-status.sh                 Config + live worker and queue health
scripts/30-infer.sh                  Run a generation via /runsync
scripts/90-destroy.sh                Delete endpoint + template (asks for confirmation)
scripts/benchmark.py                 Latency/throughput benchmark (writes bench_results.jsonl)
.env.sample                          Every setting lives here. Nothing is hardcoded.
Makefile                             make verify / deploy / status / infer / benchmark / destroy
```

## How a request flows

1. `POST https://api.runpod.ai/v2/<endpoint-id>/runsync` with the RunPod API
   key and `{"input": {"prompt": "..."}}`. The request enters the endpoint
   queue.
2. If no worker is up, RunPod starts one. FlashBoot plus the model baked into
   the image keep this short in the common case; see BENCHMARK.md for
   measured cold and warm numbers, including outliers.
3. `handler.py` loads the model into VRAM once per worker. The job runs. The
   worker stays warm for `IDLE_TIMEOUT` seconds, then scales to zero.
4. Billing runs from worker start to worker stop, per second. That includes
   model load time and the idle window. Queue wait before a worker exists is
   not billed. Zero traffic means zero compute cost.

`/runsync` waits for the result but returns early with a job ID when a cold
start outlasts its hold window; `scripts/30-infer.sh` handles that by polling
`/status/<jobId>`. Use `/run` + `/status` directly for long async jobs.

## Configuration reference (why these defaults)

| Setting | Default | Reason |
|---|---|---|
| `GPU_TYPE_IDS` | `RTX A4000, A4500, RTX 4000 Ada, RTX 2000 Ada` | Priority-ordered 16 GB tier. Won the measured provisioning shootout (about a minute to a worker; the 4090 and 24 GB tiers timed out at 15 min). Fits the 0.8B default with headroom. Past about 3B params in bf16, move up to `NVIDIA GeForce RTX 4090` (24 GB) or `NVIDIA RTX PRO 6000 Blackwell Server Edition` (96 GB) |
| `WORKERS_MIN` | `0` | Scale to zero. No idle GPU, no idle charges |
| `WORKERS_MAX` | `1` | Spend ceiling. Raise it for parallel workers; see the concurrency section of BENCHMARK.md for the cost trade-off |
| `IDLE_TIMEOUT` | `30` | Warm window after a job. Shorter is cheaper, longer avoids cold starts between close-together requests |
| `FLASHBOOT` | `true` | RunPod cold-start optimization. No extra cost |
| `EXECUTION_TIMEOUT_MS` | `600000` | Kills any single job after 10 min |
| `CONTAINER_DISK_GB` | `40` | Image (about 10 GB, model included) plus cache headroom |
| Image base | `pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime` | One image covers Ampere (A4000, sm_86) through Blackwell (sm_120, needs CUDA >= 12.8). Runtime variant, not devel, to keep size down |
| `PREFETCH_MODEL` (build arg) | default model | Baking weights into the image removes the Hugging Face download from cold starts |

## Setup

### 1. Configuration

```bash
cp .env.sample .env
```

Fill in `.env` (gitignored, read by every script):

- `RUNPOD_API_KEY`: create at [console.runpod.io > Settings > API Keys](https://console.runpod.io/user/settings).
  The account needs credits.
- `DOCKERHUB_USERNAME`, `IMAGE_REPO`: where CI publishes the image.
- `CONTAINER_REGISTRY_AUTH_ID`: only for a private Docker Hub repo.

Check it: `make verify`.

### 2. CI to Docker Hub (one time)

Under Settings > Secrets and variables > Actions on the GitHub repo:

| Kind | Name | Value |
|---|---|---|
| Secret | `DOCKERHUB_USERNAME` | Docker Hub username |
| Secret | `DOCKERHUB_TOKEN` | Docker Hub access token with Read & Write |
| Variable (optional) | `DOCKERHUB_REPO` | Image repo name; defaults to the GitHub repo name |

If the secrets live in a repo environment (this repo uses one named `Docker`),
the workflow's `environment:` key must name it. Already set here.

Every push to `main` and every `v*` tag builds and pushes `sha-<short-commit>`
(immutable, what you deploy), `latest`, and semver tags. No RunPod secret
exists in GitHub.

### 3. Deploy

```bash
make deploy TAG=sha-1a2b3c4   # pin the exact image CI built
```

First run creates a template (image + env + disk) and an endpoint (GPU list,
scaling) via `rest.runpod.io/v1`. Later runs update both in place: same
endpoint ID, same URL. There is nothing to wait for; the next request picks up
the new image.

### 4. Inference

```bash
make infer                                   # first call after idle cold-starts
make infer PROMPT="Explain GDDR7 in one line"
```

Direct call:

```bash
curl -X POST "https://api.runpod.ai/v2/<endpoint-id>/runsync" \
  -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"input": {"prompt": "Hello!", "max_new_tokens": 128, "temperature": 0.7}}'
```

Response shape:
`{"status": "COMPLETED", "output": {"completion": ..., "latency_s": ...}, "delayTime": ..., "executionTime": ...}`.
`delayTime` is queue wait plus worker spin-up in ms. `executionTime` is
handler runtime in ms.

## Operations

```bash
make status                    # worker counts, queue depth, deployed image
make benchmark                 # full latency/throughput suite (see BENCHMARK.md)
make deploy TAG=sha-<old>      # rollback: redeploy a previous immutable tag
make destroy                   # delete endpoint + template
```

- Idle cost is zero with `workersMin=0`. There is nothing to stop.
- To swap models without rebuilding: change `MODEL_ID` in `.env`, run
  `make deploy`. Models not baked into the image download on worker start,
  which makes cold starts slower.
- Worker logs: RunPod console > Serverless > endpoint. `make status` prints
  the link.
- Local smoke test without a GPU: `make build && make run`. Runs the handler
  once against `app/test_input.json` on CPU.

## Troubleshooting

- First request slow or `/runsync` returns `IN_QUEUE`: a cold start is in
  progress. The infer script polls to completion. Persistent slowness usually
  means image pull on a fresh host or `throttled` workers (GPU busy; append
  another fallback to `GPU_TYPE_IDS`).
- `Unauthorized`: bad `RUNPOD_API_KEY` or no credits.
- Image pull fails: private repo without `CONTAINER_REGISTRY_AUTH_ID`, or a
  typo in the tag.
- API field drift: the authoritative schema is the live spec at
  `https://rest.runpod.io/v1/openapi.json`.

## References

- [RunPod Serverless overview](https://docs.runpod.io/serverless/overview)
- [Handler functions](https://docs.runpod.io/serverless/workers/handler-functions)
- [Endpoint settings](https://docs.runpod.io/serverless/endpoints/endpoint-configurations)
- [Serverless pricing](https://docs.runpod.io/serverless/pricing)
- [REST API OpenAPI spec](https://rest.runpod.io/v1/openapi.json)
