#!/usr/bin/env bash
# Step 1 — create the endpoint, or roll an existing one to a new image.
#
#   ./scripts/10-deploy.sh              # uses IMAGE_TAG from .env
#   ./scripts/10-deploy.sh sha-1a2b3c4  # pin to an immutable CI tag (preferred)
#
# This is the release gate: CI only publishes images, this script — run by a
# human with Nebius credentials — decides what actually serves traffic.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need nebius jq
require NEBIUS_PROJECT_ID ENDPOINT_NAME PLATFORM PRESET CONTAINER_PORT \
        DOCKERHUB_USERNAME IMAGE_REPO IMAGE_TAG ENDPOINT_AUTH_TOKEN

IMAGE="$(image_ref "${1:-}")"
EXISTING_ID="$(endpoint_id)"

# The CLI has no in-place update subcommand, so a new image means replacing
# the endpoint. NOTE: the public tunnel URL changes; the bearer token (from
# .env) stays the same.
if [[ -n "$EXISTING_ID" ]]; then
  echo "→ Endpoint '$ENDPOINT_NAME' exists ($EXISTING_ID) — replacing it with:"
  echo "  $IMAGE"
  nebius ai endpoint delete --id "$EXISTING_ID"
  echo "→ Old endpoint deleted."
fi

# Subnet: required flag in multi-subnet projects; auto-detect when unset.
if [[ -z "${SUBNET_ID:-}" ]]; then
  SUBNET_ID="$(nebius vpc subnet list --parent-id "$NEBIUS_PROJECT_ID" --format json \
    | jq -r '.items[0].metadata.id // empty')"
  [[ -n "$SUBNET_ID" ]] || { echo "error: no subnet found in $NEBIUS_PROJECT_ID" >&2; exit 1; }
  echo "→ Auto-detected subnet: $SUBNET_ID"
fi

args=(
  --parent-id "$NEBIUS_PROJECT_ID"
  --name "$ENDPOINT_NAME"
  --image "$IMAGE"
  --platform "$PLATFORM"
  --preset "$PRESET"
  --container-port "$CONTAINER_PORT"
  --disk-size "${DISK_SIZE:-100Gi}"
  --shm-size "${SHM_SIZE:-16Gi}"
  --subnet-id "$SUBNET_ID"
  --public
  --auth token
  --token "$ENDPOINT_AUTH_TOKEN"
  --env "PORT=${CONTAINER_PORT}"
)

[[ -n "${MODEL_ID:-}" ]] && args+=(--env "MODEL_ID=${MODEL_ID}")
[[ -n "${HF_TOKEN:-}" ]] && args+=(--env "HF_TOKEN=${HF_TOKEN}")

# Private Docker Hub repo → give Nebius read-only pull credentials.
if [[ -n "${REGISTRY_USERNAME:-}" && -n "${REGISTRY_PASSWORD:-}" ]]; then
  args+=(--registry-username "$REGISTRY_USERNAME" --registry-password "$REGISTRY_PASSWORD")
fi

echo "→ Creating endpoint '$ENDPOINT_NAME' on $PLATFORM/$PRESET with:"
echo "  $IMAGE"
nebius ai endpoint create "${args[@]}"

echo
echo "→ Created. First boot pulls the image and downloads the model — track it:"
echo "  ./scripts/20-status.sh   and   ./scripts/40-logs.sh"
