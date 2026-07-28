#!/usr/bin/env bash
# Step 2 — show endpoint config, worker counts, and queue health.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need curl jq
require RUNPOD_API_KEY ENDPOINT_NAME

EP="$(rp GET /endpoints | jq --arg n "$ENDPOINT_NAME" \
  '(.endpoints? // .) | map(select(.name == $n)) | first')"
[[ "$EP" != "null" && -n "$EP" ]] || { echo "No endpoint named '$ENDPOINT_NAME'. Deploy first: ./scripts/10-deploy.sh" >&2; exit 1; }

EID="$(echo "$EP" | jq -r '.id')"
TID="$(echo "$EP" | jq -r '.templateId // empty')"
IMAGE="$([[ -n "$TID" ]] && rp GET "/templates/$TID" | jq -r '.imageName // "?"' || echo "?")"

echo "endpoint : $ENDPOINT_NAME"
echo "id       : $EID"
echo "gpu      : $(echo "$EP" | jq -r '.gpuTypeIds | join(", ")')"
echo "workers  : min=$(echo "$EP" | jq -r '.workersMin') max=$(echo "$EP" | jq -r '.workersMax') idleTimeout=$(echo "$EP" | jq -r '.idleTimeout')s"
echo "image    : $IMAGE"
echo "invoke   : $RP_RUN/$EID/runsync"
echo
echo "── live health (workers + queue) ──"
curl -sS -m 20 "$RP_RUN/$EID/health" -H "Authorization: Bearer $RUNPOD_API_KEY" | jq .
echo
echo "Worker logs live in the console: https://console.runpod.io/serverless/user/endpoint/$EID"
