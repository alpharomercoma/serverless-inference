#!/usr/bin/env bash
# Step 2 — show endpoint state and its public HTTPS URL.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need nebius jq
require ENDPOINT_NAME

ID="$(endpoint_id)"
[[ -n "$ID" ]] || { echo "No endpoint named '$ENDPOINT_NAME' found. Deploy first: ./scripts/10-deploy.sh" >&2; exit 1; }

JSON="$(nebius ai endpoint get "$ID" --format json)"
URL="$(echo "$JSON" | jq -r '.status.public_endpoints[]? | select(startswith("https://"))' | head -1)"

echo "endpoint : $ENDPOINT_NAME"
echo "id       : $ID"
echo "state    : $(echo "$JSON" | jq -r '.status.state // .status.phase // "unknown"')"
echo "image    : $(echo "$JSON" | jq -r '.spec.image // "unknown"')"
echo "url      : ${URL:-<not public yet>}"
echo
echo "Full status JSON:  nebius ai endpoint get $ID --format json | jq .status"
