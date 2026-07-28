#!/usr/bin/env bash
# Step 0 — install the Nebius CLI (if needed) and sign in via browser federation.
# Creates a CLI profile bound to your project. One profile per project/region.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require NEBIUS_PROJECT_ID

if ! command -v nebius >/dev/null 2>&1; then
  echo "→ Installing Nebius CLI..."
  curl -sSL https://storage.eu-north1.nebius.cloud/cli/install.sh | bash
  echo
  echo "CLI installed. Restart your shell (or run: exec -l \$SHELL), then re-run this script."
  exit 0
fi

echo "→ Nebius CLI: $(nebius version)"
echo "→ Creating profile for ${NEBIUS_PROJECT_ID} (a browser window will open)..."
echo "  Keep the defaults: endpoint api.nebius.cloud, auth type 'federation'."
nebius profile create --parent-id "$NEBIUS_PROJECT_ID"

echo
echo "→ Profiles:"
nebius profile list
echo
echo "Signed in. Next: ./scripts/10-deploy.sh"
