#!/usr/bin/env bash
# Step 3 — run inference against the live endpoint.
#
#   ./scripts/30-infer.sh                         # health check + default prompt
#   ./scripts/30-infer.sh "Explain GDDR7 briefly" # custom prompt
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need nebius jq curl
require ENDPOINT_NAME ENDPOINT_AUTH_TOKEN

PROMPT="${1:-Say hello from an RTX PRO 6000 on Nebius, in one sentence.}"

ID="$(endpoint_id)"
[[ -n "$ID" ]] || { echo "No endpoint named '$ENDPOINT_NAME' found. Deploy first: ./scripts/10-deploy.sh" >&2; exit 1; }
URL="$(endpoint_url "$ID")"
[[ -n "$URL" ]] || { echo "Endpoint has no public URL yet — check ./scripts/20-status.sh" >&2; exit 1; }

echo "→ GET $URL/healthz"
curl -sS -m 30 "$URL/healthz" -H "Authorization: Bearer $ENDPOINT_AUTH_TOKEN" | jq .
echo
echo "→ POST $URL/generate"
jq -n --arg p "$PROMPT" '{prompt: $p}' \
  | curl -sS -m 300 "$URL/generate" \
      -H "Authorization: Bearer $ENDPOINT_AUTH_TOKEN" \
      -H "Content-Type: application/json" \
      -d @- \
  | jq .
