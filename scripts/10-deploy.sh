#!/usr/bin/env bash
# Step 1 - create the endpoint, or roll it to a new image.
#
#   ./scripts/10-deploy.sh              # uses IMAGE_TAG from .env
#   ./scripts/10-deploy.sh sha-1a2b3c4  # pin to an immutable CI tag (preferred)
#
# RunPod separates the *template* (image + env + disk) from the *endpoint*
# (GPU type + scaling). Rolling a new image is an in-place template update,
# so the endpoint ID - and therefore the invoke URL - never changes.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need curl jq
require RUNPOD_API_KEY ENDPOINT_NAME GPU_TYPE_IDS DOCKERHUB_USERNAME IMAGE_REPO IMAGE_TAG

IMAGE="$(image_ref "${1:-}")"

# "A,B" → ["A","B"] - priority order; later entries are capacity fallbacks
GPUS_JSON="$(jq -n --arg s "$GPU_TYPE_IDS" '$s | split(",") | map(gsub("^\\s+|\\s+$"; ""))')"

# Template env vars passed into every worker
ENV_JSON="$(jq -n --arg m "${MODEL_ID:-}" --arg h "${HF_TOKEN:-}" \
  '{} + (if $m != "" then {MODEL_ID: $m} else {} end)
      + (if $h != "" then {HF_TOKEN: $h} else {} end)')"

TID="$(template_id)"
if [[ -n "$TID" ]]; then
  echo "→ Updating template $TID in place with image:"
  echo "  $IMAGE"
  BODY="$(jq -n --arg img "$IMAGE" --argjson env "$ENV_JSON" \
    --argjson disk "${CONTAINER_DISK_GB:-40}" \
    '{imageName: $img, env: $env, containerDiskInGb: $disk}')"
  rp POST "/templates/$TID/update" "$BODY" | jq -r '"  template: " + .id + " image: " + .imageName'
else
  echo "→ Creating template '$(template_name)' with image:"
  echo "  $IMAGE"
  BODY="$(jq -n --arg n "$(template_name)" --arg img "$IMAGE" \
    --argjson env "$ENV_JSON" --argjson disk "${CONTAINER_DISK_GB:-40}" \
    --arg reg "${CONTAINER_REGISTRY_AUTH_ID:-}" \
    '{name: $n, imageName: $img, isServerless: true, env: $env, containerDiskInGb: $disk}
     + (if $reg != "" then {containerRegistryAuthId: $reg} else {} end)')"
  TID="$(rp POST /templates "$BODY" | jq -r '.id // empty')"
  [[ -n "$TID" ]] || { echo "error: template creation failed" >&2; exit 1; }
  echo "  template: $TID"
fi

EID="$(endpoint_id)"
if [[ -n "$EID" ]]; then
  echo "→ Endpoint '$ENDPOINT_NAME' exists ($EID) - syncing GPU + scaling config."
  BODY="$(jq -n --argjson gpus "$GPUS_JSON" --argjson gcount "${GPU_COUNT:-1}" \
    --argjson wmin "${WORKERS_MIN:-0}" --argjson wmax "${WORKERS_MAX:-1}" \
    --argjson idle "${IDLE_TIMEOUT:-30}" --argjson exec "${EXECUTION_TIMEOUT_MS:-600000}" \
    --argjson flash "${FLASHBOOT:-true}" \
    '{gpuTypeIds: $gpus, gpuCount: $gcount, workersMin: $wmin, workersMax: $wmax,
      idleTimeout: $idle, executionTimeoutMs: $exec, flashboot: $flash}')"
  rp POST "/endpoints/$EID/update" "$BODY" | jq -r '"  endpoint: " + .id'
else
  echo "→ Creating endpoint '$ENDPOINT_NAME' on: $GPU_TYPE_IDS (scale-to-zero)."
  BODY="$(jq -n --arg n "$ENDPOINT_NAME" --arg t "$TID" --argjson gpus "$GPUS_JSON" \
    --argjson gcount "${GPU_COUNT:-1}" \
    --argjson wmin "${WORKERS_MIN:-0}" --argjson wmax "${WORKERS_MAX:-1}" \
    --argjson idle "${IDLE_TIMEOUT:-30}" --argjson exec "${EXECUTION_TIMEOUT_MS:-600000}" \
    --argjson flash "${FLASHBOOT:-true}" \
    --arg st "${SCALER_TYPE:-QUEUE_DELAY}" --argjson sv "${SCALER_VALUE:-4}" \
    '{name: $n, templateId: $t, computeType: "GPU", gpuTypeIds: $gpus,
      gpuCount: $gcount, workersMin: $wmin, workersMax: $wmax,
      idleTimeout: $idle, executionTimeoutMs: $exec, flashboot: $flash,
      scalerType: $st, scalerValue: $sv}')"
  RESP="$(rp POST /endpoints "$BODY")"
  EID="$(echo "$RESP" | jq -r '.id // empty')"
  [[ -n "$EID" ]] || { echo "error: endpoint creation failed:" >&2; echo "$RESP" | jq . >&2; exit 1; }
  echo "  endpoint: $EID"
fi

echo
echo "→ Deployed. Invoke URL:  $RP_RUN/$EID/runsync"
echo "  Workers scale from zero on the first request (cold start), then idle out."
echo "  Test it:  ./scripts/30-infer.sh"
