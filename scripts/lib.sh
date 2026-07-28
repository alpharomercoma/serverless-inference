#!/usr/bin/env bash
# Shared helpers: loads .env and wraps the RunPod REST API.
# Sourced by every script in this directory - not meant to be run directly.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"

RP_REST="https://rest.runpod.io/v1"     # control plane (endpoints, templates)
RP_RUN="https://api.runpod.ai/v2"       # data plane (run, runsync, status, health)

if [[ ! -f "$ENV_FILE" ]]; then
  echo "error: $ENV_FILE not found." >&2
  echo "       Clone the sample and fill it in:  cp .env.sample .env" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

# require VAR...  → fail loudly if a variable is empty/unset
require() {
  local v
  for v in "$@"; do
    if [[ -z "${!v:-}" ]]; then
      echo "error: required variable '$v' is empty - set it in $ENV_FILE" >&2
      exit 1
    fi
  done
}

# need CMD...  → fail loudly if a dependency is missing
need() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || { echo "error: '$c' is not installed" >&2; exit 1; }
  done
}

# rp METHOD PATH [JSON_BODY]  → authenticated call against the REST API
rp() {
  local method="$1" path="$2" body="${3:-}"
  curl -sS -X "$method" "${RP_REST}${path}" \
    -H "Authorization: Bearer $RUNPOD_API_KEY" \
    -H "Content-Type: application/json" \
    ${body:+-d "$body"}
}

image_ref() {
  echo "docker.io/${DOCKERHUB_USERNAME}/${IMAGE_REPO}:${1:-$IMAGE_TAG}"
}

template_name() { echo "${ENDPOINT_NAME}-template"; }

# The list endpoints return either a bare array or a wrapped object depending
# on API version - `.endpoints? // .` handles both.
endpoint_id() {
  rp GET /endpoints | jq -r --arg n "$ENDPOINT_NAME" \
    '(.endpoints? // .) | map(select(.name == $n)) | first | .id // empty'
}

template_id() {
  rp GET /templates | jq -r --arg n "$(template_name)" \
    '(.templates? // .) | map(select(.name == $n)) | first | .id // empty'
}
