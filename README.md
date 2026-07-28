# RunPod Serverless GPU Inference

A minimal, end-to-end setup for serving a Hugging Face model on
[RunPod Serverless](https://docs.runpod.io/serverless/overview) — true
Lambda-style GPU compute: a request arrives, a worker spins up, runs the job,
idles briefly, then **scales to zero**. You pay per second only while a worker
is running; an idle endpoint costs nothing. Default GPUs: **RTX 4090**
(~$1.10/hr flex) with an **RTX 3090 fallback** for capacity; one line in `.env`
swaps in an RTX PRO 6000 Blackwell (96 GB, ~$3.49/hr) for bigger models.

The core design decision: **CI builds, humans release.**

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
        E --> F[Endpoint\nRTX 4090 · workersMin 0]
        C -. image pull .-> F
        G[POST /runsync] --> H[worker spins up\nruns job · idles · scales to 0]
        F --- H
    end
```

Why this split: GitHub Actions never touches RunPod — it has no RunPod
credentials to leak, and a misfiring workflow can at worst push an image nobody
runs. Promoting an image is a deliberate action from an operator machine, and
because RunPod templates update **in place**, the endpoint ID and invoke URL
never change across redeploys. CI produces immutable `sha-<commit>` tags, so
rollback is just `make deploy TAG=<previous-sha>`.

> Ported from Nebius Serverless AI Endpoints (an always-on dedicated GPU VM
> billed per uptime-second — see git history). RunPod fits sparse, bursty
> traffic; the Nebius shape fits sustained load with zero cold starts.

## Repository layout

```
app/handler.py                       RunPod worker: model loads at cold start, handler per job
app/requirements.txt                 Python deps (torch comes from the CUDA base image)
app/test_input.json                  Sample job for local runs
Dockerfile                           CUDA 12.8 runtime base + default model pre-baked
.github/workflows/docker-publish.yml CI: build + push to Docker Hub. Nothing else.
scripts/00-verify.sh                 Check the RunPod API key works
scripts/10-deploy.sh                 Create/update template + endpoint (stable URL)
scripts/20-status.sh                 Config + live worker/queue health
scripts/30-infer.sh                  Run a generation via /runsync
scripts/90-destroy.sh                Delete endpoint + template (confirmed)
.env.sample                          Every knob lives here — nothing is hardcoded
Makefile                             make verify / deploy / status / infer / destroy
```

## How a request flows (and where cold starts come from)

1. `POST https://api.runpod.ai/v2/<endpoint-id>/runsync` with your RunPod API
   key and `{"input": {"prompt": "..."}}` — the request lands in the endpoint
   queue.
2. If no warm worker exists (`workersMin=0`), RunPod spins one up: FlashBoot +
   the model **pre-baked into the image** keep this to roughly tens of seconds
   instead of minutes (no Hugging Face download at boot).
3. `handler.py` loads the model into VRAM once per worker; the job runs; the
   worker stays warm for `IDLE_TIMEOUT` seconds hoping for another job, then
   scales back to zero.
4. Billing runs **only** while a worker is up — from spin-up until it fully
   stops, per second. Zero traffic = zero compute cost.

`/runsync` waits for the result; use `/run` + `/status/<jobId>` for async jobs
longer than a couple of minutes.

## Sizing (why these values)

| Setting | Value | Reason |
|---|---|---|
| `GPU_TYPE_IDS` | `RTX 4090, RTX 3090` | Priority-ordered: RunPod tries the 4090 first and falls back to the 3090 when throttled — both 24 GB, which fits ≤7B-class models in bf16. Put `NVIDIA RTX PRO 6000 Blackwell Server Edition` (96 GB) first when the model outgrows them |
| `WORKERS_MIN` | `0` | The whole point: scale to zero, no idle charges |
| `WORKERS_MAX` | `1` | Spend ceiling; raise for concurrency |
| `IDLE_TIMEOUT` | `30` | Warm window after a job — short enough to stay cheap, long enough to batch a conversation |
| `CONTAINER_DISK_GB` | `40` | ~10 GB image incl. baked model + cache headroom |
| Image base | `pytorch/pytorch:*-cuda12.8-*-runtime` | One image covers every target GPU, Ampere (3090, `sm_86`) through Blackwell (`sm_120`, which *requires* CUDA ≥ 12.8 / torch ≥ 2.7) |
| `PREFETCH_MODEL` (build arg) | default model | Baking weights into the image is the biggest cold-start win |

## Setup

### 1. Configuration — clone the sample env

```bash
cp .env.sample .env
```

Fill in `.env` (gitignored; every script reads it — nothing is hardcoded):

- `RUNPOD_API_KEY` — create at [console.runpod.io → Settings → API Keys](https://console.runpod.io/user/settings).
  The account needs credits loaded.
- `DOCKERHUB_USERNAME`, `IMAGE_REPO` — where CI publishes the image.
- Leave `CONTAINER_REGISTRY_AUTH_ID` empty for a public Docker Hub repo.

Then sanity-check: `make verify`.

### 2. Wire up CI → Docker Hub (one-time)

Under **Settings → Secrets and variables → Actions** on the GitHub repo:

| Kind | Name | Value |
|---|---|---|
| Secret | `DOCKERHUB_USERNAME` | Your Docker Hub username |
| Secret | `DOCKERHUB_TOKEN` | Docker Hub access token with **Read & Write** |
| Variable (optional) | `DOCKERHUB_REPO` | Image repo name; defaults to the GitHub repo name |

If the secrets live in a repo **environment** (e.g. `Docker`), the workflow's
`environment:` key must name it — that's already set here.

Every push to `main` (and every `v*` tag) builds and pushes
`sha-<short-commit>` (immutable, what you deploy), `latest`, and semver tags.
**Deliberately absent:** any RunPod secret in GitHub.

### 3. Deploy — from your machine, on your terms

```bash
make deploy TAG=sha-1a2b3c4   # pin the exact image CI just built
```

First run creates a serverless **template** (image + env + disk) and an
**endpoint** (GPU type, `workersMin: 0`, FlashBoot) via
`rest.runpod.io/v1`. Subsequent runs update the template in place — same
endpoint ID, same URL. There's nothing to wait for: the next request simply
picks up the new image.

### 4. Inference

```bash
make infer                                   # first call includes the cold start
make infer PROMPT="Explain GDDR7 in one line"
```

Under the hood:

```bash
curl -X POST "https://api.runpod.ai/v2/<endpoint-id>/runsync" \
  -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"input": {"prompt": "Hello!", "max_new_tokens": 128, "temperature": 0.7}}'
```

The response wraps the handler output:
`{"status": "COMPLETED", "output": {"completion": ..., "latency_s": ...}, ...}`.

## Day-2 operations

```bash
make status                    # worker counts, queue depth, current image
make deploy TAG=sha-<old>      # rollback = redeploy a previous immutable tag
make destroy                   # delete endpoint + template
```

- **Idle cost is zero** with `workersMin=0` — there is nothing to stop.
- Swap models without rebuilding: change `MODEL_ID` in `.env`, `make deploy`
  (non-baked models download on worker start — slower cold starts).
- Worker logs: RunPod console → Serverless → your endpoint (link printed by
  `make status`).
- Local smoke test without a GPU: `make build && make run` (runs the handler
  once against `app/test_input.json` on CPU).

## Troubleshooting

- **First request times out** — `/runsync` holds the connection while the
  worker cold-starts; the script allows 10 min. If it's consistently slow,
  check the endpoint page for image-pull errors or `throttled` workers (GPU
  temporarily unavailable — append another fallback to `GPU_TYPE_IDS`).
- **`Unauthorized`** — bad/expired `RUNPOD_API_KEY`, or no credits on the
  account.
- **Image pull fails** — private Docker Hub repo without
  `CONTAINER_REGISTRY_AUTH_ID`, or a typo'd tag.
- **API field drift** — the authoritative schema is the live OpenAPI spec:
  `curl https://rest.runpod.io/v1/openapi.json`.

## References

- [RunPod Serverless overview](https://docs.runpod.io/serverless/overview)
- [Handler functions](https://docs.runpod.io/serverless/workers/handler-functions)
- [Endpoint settings](https://docs.runpod.io/serverless/endpoints/manage-endpoints)
- [Serverless pricing](https://docs.runpod.io/serverless/pricing)
- [REST API OpenAPI spec](https://rest.runpod.io/v1/openapi.json)
- [RTX PRO 6000 on RunPod](https://www.runpod.io/gpu-models/rtx-pro-6000)
