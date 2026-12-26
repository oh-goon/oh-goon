#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# Fast, always: the Python package's fast unit tests (slow/daily
# tiers run only in scheduled full regression). Frontend tests run
# only for frontend-affecting candidates, and only when npm is
# available; without npm the frontend is skipped, never failed.
cd "$ROOT/backend"
uv run --offline --frozen pytest tests/unit/core -q -m "not slow and not certification"
if git -C "$ROOT" status --porcelain -- frontend/ | grep -q .; then
  if command -v npm >/dev/null 2>&1; then
    (cd "$ROOT/frontend" && npm run test -- src/features/game-tape src/app/pages/CampaignPage.test.tsx)
  else
    echo "frontend changes present but npm unavailable: skipping frontend tests"
  fi
fi
