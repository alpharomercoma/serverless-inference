#!/usr/bin/env bash
# Step 3 - run inference. The first request after idle triggers a cold start
# (worker spin-up + model into VRAM); requests on a warm worker return fast.
#
#   ./scripts/30-infer.sh                         # default prompt
#   ./scripts/30-infer.sh "Explain GDDR7 briefly" # custom prompt
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need curl jq
require RUNPOD_API_KEY ENDPOINT_NAME

PROMPT="${1:-Say hello from a serverless GPU worker on RunPod, in one sentence.}"

EID="$(endpoint_id)"
[[ -n "$EID" ]] || { echo "No endpoint named '$ENDPOINT_NAME'. Deploy first: ./scripts/10-deploy.sh" >&2; exit 1; }

echo "→ POST $RP_RUN/$EID/runsync"
RESP="$(jq -n --arg p "$PROMPT" '{input: {prompt: $p}}' \
  | curl -sS -m 600 -X POST "$RP_RUN/$EID/runsync" \
      -H "Authorization: Bearer $RUNPOD_API_KEY" \
      -H "Content-Type: application/json" \
      -d @-)"

# /runsync returns early (IN_QUEUE / IN_PROGRESS) when a cold start outlasts
# its hold window - poll the job until it reaches a terminal state.
STATUS="$(echo "$RESP" | jq -r '.status // empty')"
JOB_ID="$(echo "$RESP" | jq -r '.id // empty')"
TRIES=0
while [[ "$STATUS" == "IN_QUEUE" || "$STATUS" == "IN_PROGRESS" ]] && (( TRIES < 120 )); do
  echo "  ...$STATUS (cold start in progress)" >&2
  sleep 5
  RESP="$(curl -sS -m 30 "$RP_RUN/$EID/status/$JOB_ID" -H "Authorization: Bearer $RUNPOD_API_KEY")"
  STATUS="$(echo "$RESP" | jq -r '.status // empty')"
  TRIES=$((TRIES + 1))
done

echo "$RESP" | jq .
[[ "$STATUS" == "COMPLETED" ]]
