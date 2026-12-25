#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT/frontend"
exec npm run test -- src/features/game-tape src/app/pages/CampaignPage.test.tsx
