#!/usr/bin/env bash
# Job Ledger gate (AGENTS.md): lint, types, tests. Needs PostgreSQL 18 with the four roles
# (python -m jobledger.db.bootstrap) and migrations applied (python -m jobledger.db.migrate).
set -euo pipefail
cd "$(dirname "$0")/.."
uv run ruff check .
uv run mypy
uv run pytest -q
echo "gate: ok"
