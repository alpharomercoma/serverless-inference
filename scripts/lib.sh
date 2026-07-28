#!/usr/bin/env bash
# Shared helpers: loads .env and provides require/need/endpoint lookups.
# Sourced by every script in this directory — not meant to be run directly.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"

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
      echo "error: required variable '$v' is empty — set it in $ENV_FILE" >&2
      exit 1
    fi
  done
}

# need CMD...  → fail loudly if a dependency is missing
need() {
  local c
  for c in "$@"; do
    if ! command -v "$c" >/dev/null 2>&1; then
      echo "error: '$c' is not installed or not on PATH" >&2
      [[ "$c" == "nebius" ]] && echo "       run ./scripts/00-signin.sh first" >&2
      exit 1
    fi
  done
}

image_ref() {
  echo "docker.io/${DOCKERHUB_USERNAME}/${IMAGE_REPO}:${1:-$IMAGE_TAG}"
}

# All endpoint lookups scope to NEBIUS_PROJECT_ID explicitly — the CLI profile's
# default parent may point at a different (wrong-region) project.
endpoint_id() {
  nebius ai endpoint get-by-name --parent-id "$NEBIUS_PROJECT_ID" \
    --name "$ENDPOINT_NAME" --format json 2>/dev/null \
    | jq -r '.metadata.id // empty' || true
}

endpoint_url() {
  local id="$1"
  nebius ai endpoint get "$id" --format json \
    | jq -r '.status.public_endpoints[]? | select(startswith("https://"))' | head -1
}
