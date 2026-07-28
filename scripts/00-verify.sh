#!/usr/bin/env bash
# Step 0 — verify the RunPod API key works. No browser sign-in needed:
# RunPod auth is just the API key from console.runpod.io → Settings → API Keys.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need curl jq
require RUNPOD_API_KEY

RESP="$(rp GET /endpoints)"
if echo "$RESP" | jq -e '(.endpoints? // .) | type == "array"' >/dev/null 2>&1; then
  COUNT="$(echo "$RESP" | jq '(.endpoints? // .) | length')"
  echo "✓ API key valid. Serverless endpoints on this account: $COUNT"
  echo
  echo "Next: ./scripts/10-deploy.sh"
else
  echo "✗ API key rejected or unexpected response:" >&2
  echo "$RESP" | head -3 >&2
  exit 1
fi
