# Nebius Serverless GPU Inference — RTX PRO 6000

A minimal, end-to-end setup for serving a Hugging Face model on a
[Nebius Serverless AI Endpoint](https://docs.nebius.com/serverless/quickstart/endpoints)
backed by an **NVIDIA RTX PRO 6000 Blackwell** (`gpu-rtx6000`, 96 GB GDDR7).

The core design decision: **CI builds, humans release.**

```mermaid
flowchart LR
    subgraph GitHub["GitHub (holds ONLY Docker Hub creds)"]
        A[git push main / tag v*] --> B[Actions: build image]
        B --> C[(Docker Hub\nsha-&lt;commit&gt; + latest)]
    end
    subgraph Operator["Your machine (holds ONLY Nebius creds)"]
        D[make deploy TAG=sha-...] --> E[nebius ai endpoint\ncreate / update]
    end
    subgraph Nebius["Nebius us-central1"]
        E --> F[Serverless Endpoint\ngpu-rtx6000 · 1gpu-24vcpu-218gb]
        C -. image pull .-> F
        F --> G[HTTPS + Bearer token\n/healthz · /generate]
    end
```

Why this split: GitHub Actions never touches Nebius — it has no Nebius
credentials to leak, and a compromised or misfiring workflow can at worst push
an image nobody runs. Promoting an image to the GPU endpoint is a deliberate,
auditable action from an operator machine. CI produces immutable `sha-<commit>`
tags, so deploys are pinned and rollback is just `make deploy TAG=<previous-sha>`.

## Repository layout

```
app/main.py                          FastAPI inference server (model via MODEL_ID env)
app/requirements.txt                 Python deps (torch comes from the CUDA base image)
Dockerfile                           CUDA 12.8 runtime base — Blackwell needs cu128+
.github/workflows/docker-publish.yml CI: build + push to Docker Hub. Nothing else.
scripts/00-signin.sh                 Install Nebius CLI + browser sign-in
scripts/10-deploy.sh                 Create endpoint or roll to a new image
scripts/20-status.sh                 State + public URL
scripts/30-infer.sh                  Health check + a generation request
scripts/40-logs.sh                   Tail container logs
scripts/90-destroy.sh                Delete the endpoint (confirmed)
.env.sample                          Every knob lives here — nothing is hardcoded
Makefile                             make signin / deploy / status / infer / logs / destroy
```

## Sizing (why these values)

| Setting | Value | Reason |
|---|---|---|
| `PLATFORM` | `gpu-rtx6000` | RTX PRO 6000 Blackwell Server Edition; available in `us-central1` only |
| `PRESET` | `1gpu-24vcpu-218gb` | The only 1-GPU preset on this platform — right-sized for one model. The only other option is `8gpu-192vcpu-1744gb` (8×) |
| `DISK_SIZE` | `100Gi` | Nebius defaults to 250Gi; ~9 GB image + HF cache doesn't need that. Raise it for large models |
| `SHM_SIZE` | `16Gi` | Nebius default; fine for single-GPU inference |
| Image base | `pytorch/pytorch:*-cuda12.8-*-runtime` | Blackwell is `sm_120` → CUDA ≥ 12.8, torch ≥ 2.7. `runtime` (not `devel`) keeps the image as small as it gets |

## Setup

### 1. Configuration — clone the sample env

```bash
cp .env.sample .env
```

Fill in `.env` (it's gitignored; every script reads from it — nothing is
hardcoded anywhere else):

- `NEBIUS_PROJECT_ID` — from your console URL (`console.nebius.com/<project-id>/...`).
  Must be a **us-central1** project, since that's where `gpu-rtx6000` lives.
- `DOCKERHUB_USERNAME`, `IMAGE_REPO` — where CI publishes the image.
- `ENDPOINT_AUTH_TOKEN` — generate with `make token`.
- Leave `REGISTRY_USERNAME`/`REGISTRY_PASSWORD` empty for a public Docker Hub
  repo; for a private repo, set them to a **read-only** Docker Hub access token
  so Nebius can pull.

### 2. Sign in to Nebius (one-time)

```bash
make signin
```

Installs the CLI if missing (`curl -sSL https://storage.eu-north1.nebius.cloud/cli/install.sh | bash`),
then runs `nebius profile create --parent-id $NEBIUS_PROJECT_ID`. Keep the
defaults (endpoint `api.nebius.cloud`, auth type `federation`) — a browser
window opens for login. Verify with `nebius profile list`.

### 3. Wire up CI → Docker Hub (one-time)

Push this repo to GitHub, then add under **Settings → Secrets and variables → Actions**:

| Kind | Name | Value |
|---|---|---|
| Secret | `DOCKERHUB_USERNAME` | Your Docker Hub username |
| Secret | `DOCKERHUB_TOKEN` | Docker Hub access token with **Read & Write** ([create one](https://hub.docker.com/settings/security)) |
| Variable (optional) | `DOCKERHUB_REPO` | Image repo name; defaults to the GitHub repo name. Keep it equal to `IMAGE_REPO` in `.env` |

Every push to `main` (and every `v*` tag) builds and pushes:
- `sha-<short-commit>` — immutable, what you deploy
- `latest` — convenience pointer to main
- `<semver>` — on version tags

**Deliberately absent:** any Nebius secret in GitHub. The workflow cannot
deploy; the run summary just prints the `make deploy` command for you.

### 4. Deploy — from your machine, on your terms

```bash
# first deploy (uses IMAGE_TAG from .env)
make deploy

# subsequent releases: pin the exact image CI just built
make deploy TAG=sha-1a2b3c4
```

`scripts/10-deploy.sh` auto-detects your project subnet and runs, on first
deploy:

```bash
nebius ai endpoint create \
  --name "$ENDPOINT_NAME" \
  --image "docker.io/$DOCKERHUB_USERNAME/$IMAGE_REPO:$TAG" \
  --platform gpu-rtx6000 \
  --preset 1gpu-24vcpu-218gb \
  --container-port 8080 \
  --disk-size 100Gi --shm-size 16Gi \
  --subnet-id "$SUBNET_ID" \
  --public \
  --auth token --token "$ENDPOINT_AUTH_TOKEN" \
  --env "MODEL_ID=$MODEL_ID" ...
```

If the endpoint already exists, the script **replaces** it (delete + create) —
the CLI has no in-place update. The public URL changes on each redeploy; the
bearer token stays the same. Re-run `make status` for the fresh URL.

First boot pulls the image and downloads the model; watch with
`make status` and `make logs ARGS="--follow"`.

### 5. Inference

```bash
make infer                                   # health check + default prompt
make infer PROMPT="Explain GDDR7 in one line"
```

Under the hood — the endpoint is plain HTTPS with a bearer token:

```bash
URL=$(./scripts/20-status.sh | awk '/^url/ {print $3}')

curl "$URL/healthz" -H "Authorization: Bearer $ENDPOINT_AUTH_TOKEN"

curl "$URL/generate" \
  -H "Authorization: Bearer $ENDPOINT_AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Hello!", "max_new_tokens": 128, "temperature": 0.7}'
```

Requests without the token get `401/403` from Nebius before ever reaching the app.

## Day-2 operations

```bash
make status                       # state, image, public URL
make logs ARGS="--follow"         # live container logs
nebius ai endpoint stop  --id ID  # pause — GPU billing stops, URL kept
nebius ai endpoint start --id ID  # resume
make deploy TAG=sha-<old>         # rollback = redeploy a previous immutable tag
make destroy                      # delete endpoint + boot disk (confirmed prompt)
```

Swap the model without rebuilding the image — it's just an env var: change
`MODEL_ID` in `.env` and re-run `make deploy` (the endpoint is replaced with
the new value). 96 GB VRAM fits far larger models than the default; bump
`DISK_SIZE` if the weights outgrow the cache disk.

## Troubleshooting

- **`gpu-rtx6000` rejected / quota errors** — the platform exists only in
  `us-central1`; your project (and CLI profile) must live there, with ≥1 VM and
  ≥1 VPC quota.
- **Image pull fails** — private Docker Hub repo without
  `REGISTRY_USERNAME`/`REGISTRY_PASSWORD` in `.env`, or a typo'd tag. Check
  `make logs`.
- **`/generate` returns 503** — model still loading (first boot downloads
  weights). `/healthz` reports `"status": "loading"` until ready.
- **CLI flag drift** — Serverless AI is a fast-moving product; if a flag is
  renamed, `nebius ai endpoint create --help` and the
  [endpoint management docs](https://docs.nebius.com/serverless/endpoints/manage)
  are authoritative.

## References

- [Serverless endpoints quickstart](https://docs.nebius.com/serverless/quickstart/endpoints)
- [Managing endpoints](https://docs.nebius.com/serverless/endpoints/manage)
- [VM platforms & presets (gpu-rtx6000)](https://docs.nebius.com/compute/virtual-machines/types)
- [Nebius CLI quickstart](https://docs.nebius.com/cli/quickstart)
- [RTX PRO 6000 on Nebius](https://nebius.com/compute/rtx-6000)
