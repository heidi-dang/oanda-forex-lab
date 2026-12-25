#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_DIR="$(mktemp -d)"
API_PID=""
LOG_FILE="$TEMP_DIR/api.log"

cleanup() {
  if [[ -n "$API_PID" ]]; then
    kill "$API_PID" 2>/dev/null || true
    wait "$API_PID" 2>/dev/null || true
  fi
  rm -rf "$TEMP_DIR"
}
trap cleanup EXIT INT TERM

export APP_ENV=test
export EXECUTION_MODE=simulation
export TRADING_STARTUP_STATE=paused
export BROKER_ORDER_SUBMISSION_ENABLED=false
export PRACTICE_ORDER_SUBMISSION_APPROVED=false
export PRACTICE_ACCOUNT_IS_DEDICATED=false
export PRACTICE_CLIENT_EXTENSIONS_SUPPORTED=false
export DATABASE_URL="sqlite:///$TEMP_DIR/fullstack.sqlite"
export SESSION_SECRET="fullstack-e2e-only-session-secret-0123456789"
export OANDA_PRACTICE_ACCOUNT_ID="SYNTHETIC-FULLSTACK-TEST-ACCOUNT"
export PRACTICE_ACCOUNT_HASH_KEY="synthetic-fullstack-test-identity-key-000000000000"
export OWNER_PASSWORD_HASH="$(
  uv run --project "$ROOT_DIR" --locked python -c \
    'from argon2 import PasswordHasher; print(PasswordHasher().hash("SYNTHETIC-S7-FULLSTACK-OWNER-PASSWORD"))'
)"
export APP_PUBLIC_ORIGIN="http://127.0.0.1:4174"
unset OANDA_PRACTICE_TOKEN

cd "$TEMP_DIR"
export PYTHONPATH="$ROOT_DIR"
uv run --project "$ROOT_DIR" --locked python -c \
  "from alembic import command; from alembic.config import Config; c=Config('$ROOT_DIR/alembic.ini'); c.set_main_option('script_location', '$ROOT_DIR/migrations'); command.upgrade(c, 'head')"
uv run --project "$ROOT_DIR" --locked python -c \
  "from backend.core.config import Settings; from backend.execution.practice import PracticeExecutionService; from backend.storage.database import create_database_engine, create_session_factory; settings=Settings(); engine=create_database_engine(settings); sessions=create_session_factory(engine); service=PracticeExecutionService(settings, allow_sqlite_for_tests=True); session=sessions(); service.startup_pause(session); session.close(); engine.dispose()"

uv run --project "$ROOT_DIR" --locked uvicorn backend.main:app \
  --host 127.0.0.1 --port 18088 --workers 1 --no-proxy-headers \
  >"$LOG_FILE" 2>&1 &
API_PID=$!

for _ in $(seq 1 100); do
  if curl --fail --silent http://127.0.0.1:18088/api/healthz >/dev/null; then
    break
  fi
  if ! kill -0 "$API_PID" 2>/dev/null; then
    cat "$TEMP_DIR/api.log" >&2
    exit 1
  fi
  sleep 0.2
done
curl --fail --silent http://127.0.0.1:18088/api/healthz >/dev/null

cd "$ROOT_DIR"
VITE_API_PROXY_TARGET=http://127.0.0.1:18088 \
  PORT=4174 BASE_PATH=/ pnpm --filter @workspace/oanda-forex-lab run dev -- --host 127.0.0.1
