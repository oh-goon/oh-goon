#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT/backend"
uv run --offline --frozen --no-sync pytest tests/unit/core/test_scout_findings.py -q
uv run --offline --frozen --no-sync ruff check src/oh_goon/scout tests/unit/core/test_scout_findings.py
