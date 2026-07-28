#!/usr/bin/env bash
# Tear the endpoint down (removes the endpoint and its boot disk).
# GPU billing stops. To merely pause instead:  nebius ai endpoint stop --id <id>
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need nebius jq
require ENDPOINT_NAME

ID="$(endpoint_id)"
[[ -n "$ID" ]] || { echo "No endpoint named '$ENDPOINT_NAME' found — nothing to delete."; exit 0; }

echo "About to DELETE endpoint '$ENDPOINT_NAME' ($ID). This cannot be undone."
read -r -p "Type the endpoint name to confirm: " CONFIRM
[[ "$CONFIRM" == "$ENDPOINT_NAME" ]] || { echo "Aborted."; exit 1; }

nebius ai endpoint delete --id "$ID"
echo "Deleted."
