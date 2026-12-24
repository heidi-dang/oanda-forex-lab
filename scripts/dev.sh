#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

uv run --locked uvicorn backend.main:app \
  --host 0.0.0.0 \
  --port "${API_PORT:-8080}" \
  --reload
