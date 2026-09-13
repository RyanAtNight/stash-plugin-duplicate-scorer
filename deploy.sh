#!/usr/bin/env bash
# Thin wrapper so existing muscle-memory still works.
# Prefer: npm run deploy:local
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
if command -v npm >/dev/null 2>&1; then
  exec npm run deploy:local
fi
exec node scripts/deploy-local.mjs
