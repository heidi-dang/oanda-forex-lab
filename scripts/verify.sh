#!/usr/bin/env bash
set -euo pipefail

uv sync --locked
uv run --locked ruff check backend tests migrations scripts
uv run --locked ruff format --check backend tests migrations scripts
uv run --locked mypy backend scripts/check_openapi_contract.py scripts/create_owner_hash.py scripts/test_migration_0004.py scripts/test_migration_0010.py scripts/test_migration_0012.py scripts/test_migration_0013.py scripts/test_migration_0014.py scripts/test_migration_0015.py scripts/backup_restore_drill.py
uv run --locked python -m scripts.check_openapi_contract
uv run --locked pytest \
  --cov-branch \
  --cov=backend.core.config \
  --cov=backend.core.status \
  --cov=backend.api.auth \
  --cov=backend.api.execution \
  --cov=backend.brokers.oanda_read_only \
  --cov=backend.brokers.oanda_practice_orders \
  --cov=backend.brokers.oanda_schemas \
  --cov=backend.market_data.calendar \
  --cov=backend.market_data.ingest \
  --cov=backend.market_data.schemas \
  --cov=backend.storage.models \
  --cov=backend.domain.signals \
  --cov=backend.strategies.baselines \
  --cov=backend.risk.engine \
  --cov=backend.simulation.engine \
  --cov=backend.backtesting.accounting \
  --cov=backend.backtesting.experiments \
  --cov=backend.backtesting.service \
  --cov=backend.backtesting.metrics \
  --cov=backend.backtesting.splits \
  --cov=backend.backtesting.runner \
  --cov=backend.backtesting.exports \
  --cov=backend.execution.practice \
  --cov=backend.execution.reductions \
  --cov=backend.execution.state \
  --cov=backend.main \
  --cov-report=term-missing \
  --cov-report=json:/tmp/oanda-s1-coverage.json \
  --cov-fail-under=80
uv run --locked python -c 'import json; files = json.load(open("/tmp/oanda-s1-coverage.json"))["files"]; coverage = {name: files[name]["summary"]["percent_branches_covered"] for name in ("backend/core/config.py", "backend/risk/engine.py", "backend/execution/state.py")}; assert all(value > 90 for value in coverage.values()), f"config/risk/state branch coverage below 90%: {coverage}"'
audit_python=$(uv run --locked python -c 'import sys; print(sys.executable)')
PIPAPI_PYTHON_LOCATION="$audit_python" uv run --locked pip-audit --local
db=$(mktemp /tmp/oanda-phase0-migration-XXXXXX.db)
trap 'rm -f "$db"' EXIT
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked alembic upgrade head
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -m scripts.test_migration_0012
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -m scripts.test_migration_0013
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -m scripts.test_migration_0014
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -m scripts.test_migration_0015
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -c 'from sqlalchemy import inspect; from backend.core.config import Settings; from backend.storage.database import create_database_engine; engine = create_database_engine(Settings()); assert {"auth_sessions", "login_attempts", "owner_credentials", "market_candles", "dataset_manifests", "dataset_candles", "research_experiments", "research_trials", "holdout_releases", "research_experiment_events", "research_jobs", "research_reports", "strategy_versions", "risk_policy_versions", "paper_portfolios", "paper_ledger_events", "paper_audit_events", "paper_position_lots", "paper_equity_snapshots", "paper_risk_decisions", "practice_runtime_control", "practice_order_intents", "practice_risk_snapshots", "practice_broker_transactions", "practice_trade_projections", "practice_reconciliation_records", "practice_risk_reduction_intents", "audit_events", "alert_monitor_state", "alert_events"} <= set(inspect(engine).get_table_names())'
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked alembic downgrade 0003_practice_execution
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -m scripts.test_migration_0004
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked alembic downgrade base
DATABASE_URL="sqlite:///$db" APP_ENV=test uv run --locked python -c 'from sqlalchemy import inspect; from backend.core.config import Settings; from backend.storage.database import create_database_engine; engine = create_database_engine(Settings()); assert not {"auth_sessions", "login_attempts", "owner_credentials", "market_candles", "dataset_manifests", "dataset_candles", "research_experiments", "research_trials", "holdout_releases", "research_experiment_events", "research_jobs", "research_reports", "strategy_versions", "risk_policy_versions", "paper_portfolios", "paper_ledger_events", "paper_audit_events", "paper_position_lots", "paper_equity_snapshots", "paper_risk_decisions", "practice_runtime_control", "practice_order_intents", "practice_risk_snapshots", "practice_broker_transactions", "practice_trade_projections", "practice_reconciliation_records", "practice_risk_reduction_intents", "audit_events", "alert_monitor_state", "alert_events"} & set(inspect(engine).get_table_names())'
pnpm run typecheck
pnpm --filter @workspace/oanda-forex-lab run typecheck
PORT=20044 BASE_PATH=/ pnpm --filter @workspace/oanda-forex-lab run build
