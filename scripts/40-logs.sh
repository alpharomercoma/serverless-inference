#!/usr/bin/env bash
# Tail endpoint logs. Extra args pass through to the CLI, e.g.:
#   ./scripts/40-logs.sh --follow --since 10m --timestamps
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

need nebius jq
require ENDPOINT_NAME

ID="$(endpoint_id)"
[[ -n "$ID" ]] || { echo "No endpoint named '$ENDPOINT_NAME' found." >&2; exit 1; }

nebius ai endpoint logs "$ID" "$@"
