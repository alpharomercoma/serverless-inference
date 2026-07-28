#!/usr/bin/env bash
# Tear down the endpoint and its template. With WORKERS_MIN=0 an idle endpoint
# already costs nothing to keep - destroy is for when you're done for good.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need curl jq
require RUNPOD_API_KEY ENDPOINT_NAME

EID="$(endpoint_id)"
TID="$(template_id)"
[[ -n "$EID" || -n "$TID" ]] || { echo "Nothing named '$ENDPOINT_NAME' to delete."; exit 0; }

echo "About to DELETE endpoint '${EID:-none}' and template '${TID:-none}'. This cannot be undone."
read -r -p "Type the endpoint name to confirm: " CONFIRM
[[ "$CONFIRM" == "$ENDPOINT_NAME" ]] || { echo "Aborted."; exit 1; }

[[ -n "$EID" ]] && { rp DELETE "/endpoints/$EID" >/dev/null; echo "Endpoint deleted."; }
[[ -n "$TID" ]] && { rp DELETE "/templates/$TID" >/dev/null; echo "Template deleted."; }
