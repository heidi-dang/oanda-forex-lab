from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.api.auth import SESSION_COOKIE
from backend.api.paper import _paper_event_item
from backend.backtesting.experiments import begin_trial, complete_trial
from backend.backtesting.jobs import cancel, claim, enqueue, requeue
from backend.backtesting.runner import BacktestReport, run_backtest
from backend.backtesting.service import create_backtest_experiment
from backend.backtesting.worker import run_one_job
from backend.core.config import Settings
from backend.main import create_app
from backend.market_data.ingest import persist_candle_batch
from backend.paper.service import (
    create_paper_portfolio,
    paper_portfolio_events,
    pause_paper_portfolio,
    process_paper_batch,
    recover_running_paper_portfolios,
    start_paper_portfolio,
)
from backend.storage.models import (
    Base,
    PaperEquitySnapshotRecord,
    PaperLedgerEventRecord,
    PaperPortfolioRecord,
    PaperRiskDecisionRecord,
    PracticeOrderIntent,
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchReportRecord,
    ResearchTrialRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)
from backend.strategies.baselines import NoTradeStrategy
from tests.test_phase3_backtesting import (
    CycleStrategy,
    make_batch,
    make_costs,
    make_request,
    make_spec,
)

OWNER = "a" * 32
NOW = datetime(2026, 12, 25, tzinfo=UTC)


def _environment(path: Path) -> tuple[sessionmaker[Session], str]:
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    batch = make_batch(120)
    strategy = NoTradeStrategy()
    request = make_request()
    costs = make_costs()
    instrument = make_spec()
    with sessions() as db:
        persist_candle_batch(db, batch)
        strategy_record = StrategyVersionRecord(
            id=str(uuid4()),
            owner_key=OWNER,
            strategy_id=strategy.strategy_id,
            semantic_version=strategy.strategy_version,
            parameters_json="{}",
            content_hash=strategy.parameter_hash,
            approved=True,
            created_at=NOW,
        )
        policy_record = RiskPolicyVersionRecord(
            id=str(uuid4()),
            owner_key=OWNER,
            policy_id="synthetic-policy",
            semantic_version=request.risk_policy.version,
            policy_json=request.risk_policy.model_dump_json(),
            content_hash=request.risk_policy.policy_hash,
            approved=True,
            created_at=NOW,
        )
        db.add_all((strategy_record, policy_record))
        db.commit()
        experiment = create_backtest_experiment(
            db,
            owner_key=OWNER,
            batch=batch,
            strategy=strategy,
            instrument_spec=instrument,
            costs=costs,
            request=request,
        )
        job = enqueue(
            db,
            owner=OWNER,
            experiment_id=experiment.id,
            key="synthetic-research-job",
            request_hash=sha256(b"synthetic research request").hexdigest(),
        )
        job_id = job.id
    return sessions, job_id


def test_job_worker_publishes_only_complete_sealed_report(tmp_path: Path) -> None:
    sessions, job_id = _environment(tmp_path / "research-worker.db")
    with sessions() as db:
        job = db.get(ResearchJobRecord, job_id)
        assert job is not None and job.state == "queued"

    assert run_one_job(sessions, worker="worker-test")

    with sessions() as db:
        job = db.get(ResearchJobRecord, job_id)
        report = db.scalar(
            select(ResearchReportRecord).where(ResearchReportRecord.job_id == job_id)
        )
        trial = db.scalar(select(ResearchTrialRecord).where(ResearchTrialRecord.job_id == job_id))
        assert (
            job is not None
            and job.state == "succeeded"
            and job.progress == 100
            and job.stage == "succeeded"
        )
        assert report is not None and report.holdout_state == "sealed"
        assert sha256(report.metrics_json.encode()).hexdigest() == report.artifact_hash
        assert trial is not None and trial.state == "succeeded"
        artifact = BacktestReport.model_validate_json(report.metrics_json)
        assert artifact.holdout_disclosure == "sealed"
        assert not artifact.manifest.holdout_inspected
        assert all(not split.cases for split in artifact.split_reports if not split.visible)
        assert db.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0


def test_paper_replay_pauses_and_resumes_from_its_persisted_cursor(tmp_path: Path) -> None:
    sessions, job_id = _environment(tmp_path / "paper-replay.db")
    assert run_one_job(sessions, worker="worker-test")

    with sessions() as db:
        report_row = db.scalar(
            select(ResearchReportRecord).where(ResearchReportRecord.job_id == job_id)
        )
        assert report_row is not None
        report = BacktestReport.model_validate_json(report_row.metrics_json)
        selected_split = next(
            split for split in report.split_reports if split.visible and split.cases
        )
        selected_case = selected_split.cases[0]
        portfolio = create_paper_portfolio(
            db,
            owner_key=OWNER,
            name="Synthetic replay",
            report_id=report_row.id,
            window_name=selected_split.window.name,
            scenario_name=selected_case.scenario.name,
        )
        portfolio_id = portfolio.id
        assert portfolio.state == "paused"
        assert portfolio.research_report_id == report_row.id
        assert portfolio.replay_event_count > 0

    with sessions() as db:
        started = start_paper_portfolio(db, owner_key=OWNER, portfolio_id=portfolio_id)
        assert started is not None and started.state == "running"
        assert process_paper_batch(db, portfolio_id=portfolio_id, owner_key=OWNER, limit=2)

    with sessions() as db:
        paused = pause_paper_portfolio(db, owner_key=OWNER, portfolio_id=portfolio_id)
        assert paused is not None and paused.state == "paused"
        first_cursor = paused.last_event_seq
        assert first_cursor == 2
        restarted = start_paper_portfolio(db, owner_key=OWNER, portfolio_id=portfolio_id)
        assert restarted is not None and restarted.state == "running"

    with sessions() as db:
        assert recover_running_paper_portfolios(db) == 1
        recovered = db.get(PaperPortfolioRecord, portfolio_id)
        assert recovered is not None
        assert recovered.state == "paused"
        assert recovered.last_event_seq == first_cursor
        resumed = start_paper_portfolio(db, owner_key=OWNER, portfolio_id=portfolio_id)
        assert resumed is not None and resumed.state == "running"

    for _ in range(100):
        with sessions() as db:
            process_paper_batch(db, portfolio_id=portfolio_id, owner_key=OWNER, limit=10)
            portfolio = db.get(PaperPortfolioRecord, portfolio_id)
            assert portfolio is not None
            if portfolio.last_event_seq >= portfolio.replay_event_count:
                break
    else:
        raise AssertionError("Paper replay did not reach its persisted completion cursor")

    with sessions() as db:
        portfolio = db.get(PaperPortfolioRecord, portfolio_id)
        events = paper_portfolio_events(
            db,
            owner_key=OWNER,
            portfolio_id=portfolio_id,
            limit=100,
        )
        snapshots = db.scalars(
            select(PaperEquitySnapshotRecord).where(
                PaperEquitySnapshotRecord.portfolio_id == portfolio_id
            )
        ).all()
        assert portfolio is not None
        assert portfolio.state == "paused"
        assert portfolio.generation == 5
        assert portfolio.last_event_seq == portfolio.replay_event_count
        assert events is not None
        assert len(events) == portfolio.replay_event_count
        assert len({event.source_event_id for event in events}) == len(events)
        assert all(event.payload_hash and event.event_type == "mark" for event in events)
        assert snapshots
        assert all(snapshot.source_mark_id and snapshot.nav > 0 for snapshot in snapshots)
        assert (
            db.scalar(
                select(func.count())
                .select_from(PaperRiskDecisionRecord)
                .where(PaperRiskDecisionRecord.portfolio_id == portfolio_id)
            )
            == 0
        )
        assert db.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0


def test_queued_job_can_be_cancelled_without_publishing_a_report(tmp_path: Path) -> None:
    sessions, job_id = _environment(tmp_path / "cancel-job.db")
    with sessions() as db:
        job = db.get(ResearchJobRecord, job_id)
        assert job is not None
        cancelled = cancel(db, owner=OWNER, job_id=job_id)
        assert cancelled is not None and cancelled.state == "cancelled"

    assert not run_one_job(sessions, worker="worker-test")
    with sessions() as db:
        assert db.get(ResearchJobRecord, job_id).state == "cancelled"
        assert (
            db.scalar(
                select(func.count())
                .select_from(ResearchReportRecord)
                .where(ResearchReportRecord.job_id == job_id)
            )
            == 0
        )
        assert db.scalar(select(func.count()).select_from(ResearchTrialRecord)) == 0


def test_interrupted_research_job_reuses_its_started_trial_after_reclaim(tmp_path: Path) -> None:
    sessions, job_id = _environment(tmp_path / "research-restart.db")
    input_hash = sha256(b"immutable research inputs").hexdigest()
    with sessions() as db:
        first_claim = claim(db, worker="worker-first")
        assert first_claim is not None and first_claim.id == job_id
        first_trial = begin_trial(
            db,
            experiment_id=first_claim.experiment_id,
            owner_key=OWNER,
            input_hash=input_hash,
            job_id=job_id,
            lease_owner="worker-first",
            lease_epoch=first_claim.lease_epoch,
        )
        assert requeue(
            db,
            job_id=job_id,
            worker="worker-first",
            epoch=first_claim.lease_epoch,
        )

    with sessions() as db:
        second_claim = claim(db, worker="worker-restarted")
        assert second_claim is not None and second_claim.id == job_id
        resumed_trial = begin_trial(
            db,
            experiment_id=second_claim.experiment_id,
            owner_key=OWNER,
            input_hash=input_hash,
            job_id=job_id,
            lease_owner="worker-restarted",
            lease_epoch=second_claim.lease_epoch,
        )
        assert resumed_trial.id == first_trial.id
        assert resumed_trial.trial_number == 1
        complete_trial(
            db,
            trial_id=resumed_trial.id,
            owner_key=OWNER,
            state="cancelled",
        )
        assert db.scalar(select(func.count()).select_from(ResearchTrialRecord)) == 1


def test_paper_replay_persists_synthetic_intents_fills_fees_and_risk_evidence(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'paper-fills.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    batch = make_batch(120)
    strategy = CycleStrategy()
    request = make_request()
    costs = make_costs()
    instrument = make_spec()

    with sessions() as db:
        persist_candle_batch(db, batch)
        strategy_row = StrategyVersionRecord(
            id=str(uuid4()),
            owner_key=OWNER,
            strategy_id=strategy.strategy_id,
            semantic_version=strategy.strategy_version,
            parameters_json="{}",
            content_hash=strategy.parameter_hash,
            approved=True,
            created_at=NOW,
        )
        policy_row = RiskPolicyVersionRecord(
            id=str(uuid4()),
            owner_key=OWNER,
            policy_id="synthetic-policy",
            semantic_version=request.risk_policy.version,
            policy_json=request.risk_policy.model_dump_json(),
            content_hash=request.risk_policy.policy_hash,
            approved=True,
            created_at=NOW,
        )
        db.add_all((strategy_row, policy_row))
        db.commit()
        experiment = create_backtest_experiment(
            db,
            owner_key=OWNER,
            batch=batch,
            strategy=strategy,
            instrument_spec=instrument,
            costs=costs,
            request=request,
        )
        job = enqueue(
            db,
            owner=OWNER,
            experiment_id=experiment.id,
            key="synthetic-filled-report",
            request_hash=sha256(b"synthetic filled report").hexdigest(),
        )
        job.state = "succeeded"
        job.progress = 100
        job.stage = "succeeded"
        report = run_backtest(batch, strategy, instrument, costs, request)
        artifact = json.dumps(
            report.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        manifest = json.dumps(
            report.manifest.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        report_row = ResearchReportRecord(
            id=str(uuid4()),
            job_id=job.id,
            owner_key=OWNER,
            execution_mode="simulation",
            manifest_hash=sha256(manifest.encode()).hexdigest(),
            artifact_hash=sha256(artifact.encode()).hexdigest(),
            metrics_json=artifact,
            holdout_state="sealed",
            created_at=NOW,
        )
        db.add(report_row)
        db.commit()
        visible_split = next(
            split for split in report.split_reports if split.visible and split.cases
        )
        visible_case = visible_split.cases[0]
        assert visible_case.strategy_result.fills
        portfolio = create_paper_portfolio(
            db,
            owner_key=OWNER,
            name="Filled report replay",
            report_id=report_row.id,
            window_name=visible_split.window.name,
            scenario_name=visible_case.scenario.name,
        )

    with sessions() as db:
        start_paper_portfolio(db, owner_key=OWNER, portfolio_id=portfolio.id)
    for _ in range(100):
        with sessions() as db:
            process_paper_batch(db, portfolio_id=portfolio.id, owner_key=OWNER, limit=100)
            stored = db.get(PaperPortfolioRecord, portfolio.id)
            assert stored is not None
            if stored.last_event_seq >= stored.replay_event_count:
                break
    else:
        raise AssertionError("Filled paper replay did not complete")

    with sessions() as db:
        event_types = set(
            db.scalars(
                select(PaperLedgerEventRecord.event_type).where(
                    PaperLedgerEventRecord.portfolio_id == portfolio.id
                )
            ).all()
        )
        decision_count = db.scalar(
            select(func.count())
            .select_from(PaperRiskDecisionRecord)
            .where(PaperRiskDecisionRecord.portfolio_id == portfolio.id)
        )
        assert {"intent", "fill", "fee", "mark"} <= event_types
        assert decision_count is not None and decision_count > 0
        intent_event = db.scalar(
            select(PaperLedgerEventRecord).where(
                PaperLedgerEventRecord.portfolio_id == portfolio.id,
                PaperLedgerEventRecord.event_type == "intent",
            )
        )
        assert intent_event is not None
        intent_view = _paper_event_item(db, intent_event)
        assert intent_view.risk_decision in {"approved", "rejected", "risk_reducing"}
        assert intent_view.decision_id
        assert intent_view.risk_reason_codes
        assert intent_view.liquidity_observed is False
        assert db.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0


def test_owner_api_runs_research_report_export_and_paper_replay(tmp_path: Path) -> None:
    database_path = tmp_path / "owner-api.db"
    engine = create_engine(f"sqlite:///{database_path}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    batch = make_batch(120)
    strategy = NoTradeStrategy()
    request = make_request()
    with sessions() as db:
        persist_candle_batch(db, batch)
        strategy_row = StrategyVersionRecord(
            id=str(uuid4()),
            owner_key="owner",
            strategy_id=strategy.strategy_id,
            semantic_version=strategy.strategy_version,
            parameters_json="{}",
            content_hash=strategy.parameter_hash,
            approved=True,
            created_at=NOW,
        )
        policy_row = RiskPolicyVersionRecord(
            id=str(uuid4()),
            owner_key="owner",
            policy_id="synthetic-policy",
            semantic_version=request.risk_policy.version,
            policy_json=request.risk_policy.model_dump_json(),
            content_hash=request.risk_policy.policy_hash,
            approved=True,
            created_at=NOW,
        )
        db.add_all((strategy_row, policy_row))
        db.commit()
        strategy_version_id = strategy_row.id
        policy_version_id = policy_row.id
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("synthetic-research-owner"),
        database_url=f"sqlite:///{database_path}",
    )
    app = create_app(settings, database_engine=engine)
    payload = {
        "datasetHash": batch.dataset_hash,
        "strategyVersionId": strategy_version_id,
        "riskPolicyVersionId": policy_version_id,
        "startingBalance": "10000",
        "gapStressPriceBuffer": "0.0005",
        "instrumentSpec": {
            "name": "EUR_USD",
            "type": "CURRENCY",
            "displayName": "EUR/USD",
            "pipLocation": -4,
            "displayPrecision": 5,
            "tradeUnitsPrecision": 0,
            "minimumTradeSize": "1",
            "marginRate": "0.05",
        },
        "simulationCosts": {
            "account_currency": "USD",
            "quote_to_account_rate": "1",
            "commission_per_unit": "0.00005",
            "slippage_price": "0.00001",
            "financing_per_unit_per_bar": "0.0000001",
            "assumption_label": "Synthetic test-only assumptions.",
        },
    }
    try:
        with TestClient(app, base_url="https://lab.example") as client:
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-research-owner"},
            )
            assert login.status_code == 200
            assert client.cookies.get(SESSION_COOKIE)
            headers = {
                "Origin": "https://lab.example",
                "X-CSRF-Token": login.json()["csrfToken"],
                "Idempotency-Key": "owner-api-job",
            }
            queued = client.post("/api/v1/research/jobs", headers=headers, json=payload)
            repeated = client.post("/api/v1/research/jobs", headers=headers, json=payload)
            changed_payload = {**payload, "startingBalance": "11000"}
            conflict = client.post(
                "/api/v1/research/jobs",
                headers=headers,
                json=changed_payload,
            )
            second_job = client.post(
                "/api/v1/research/jobs",
                headers={**headers, "Idempotency-Key": "second-active-job"},
                json=payload,
            )
            assert queued.status_code == 202, queued.text
            assert repeated.status_code == 202
            assert repeated.json()["jobId"] == queued.json()["jobId"]
            assert queued.json()["experimentVersion"] == 1
            assert queued.json()["reportId"] is None
            assert conflict.status_code == 409
            assert second_job.status_code == 429

            assert run_one_job(sessions, worker="worker-test")
            job = client.get(f"/api/v1/research/jobs/{queued.json()['jobId']}")
            assert job.status_code == 200 and job.json()["state"] == "succeeded"
            with sessions() as db:
                report_row = db.scalar(
                    select(ResearchReportRecord).where(
                        ResearchReportRecord.job_id == queued.json()["jobId"]
                    )
                )
                assert report_row is not None
                assert job.json()["reportId"] == report_row.id
                report = BacktestReport.model_validate_json(report_row.metrics_json)
                visible_split = next(
                    split for split in report.split_reports if split.visible and split.cases
                )
                visible_case = visible_split.cases[0]
            listed_jobs = client.get("/api/v1/research/jobs")
            assert listed_jobs.status_code == 200
            listed_job = next(
                item
                for item in listed_jobs.json()["items"]
                if item["jobId"] == queued.json()["jobId"]
            )
            assert listed_job["reportId"] == report_row.id
            assert listed_job["experimentVersion"] == job.json()["experimentVersion"]

            report_response = client.get(f"/api/v1/research/reports/{report_row.id}")
            exported = client.get(
                f"/api/v1/exports/manifest/{report_row.id}",
            )
            assert report_response.status_code == 200
            assert report_response.json()["sealState"] == "sealed"
            assert all(
                not split["cases"]
                for split in report_response.json()["report"]["split_reports"]
                if not split["visible"]
            )
            assert exported.status_code == 200
            assert exported.json()["contentType"] == "application/json"
            manifest_export = json.loads(exported.json()["content"])
            assert manifest_export["holdout_inspected"] is False
            with sessions() as db:
                experiment = db.scalar(
                    select(ResearchExperimentRecord).where(
                        ResearchExperimentRecord.id == queued.json()["experimentId"]
                    )
                )
                assert experiment is not None
                expected_version = experiment.version
            frozen = client.post(
                f"/api/v1/research/experiments/{queued.json()['experimentId']}/freeze",
                headers={
                    "Origin": "https://lab.example",
                    "X-CSRF-Token": login.json()["csrfToken"],
                },
                json={"expectedVersion": expected_version},
            )
            released = client.post(
                f"/api/v1/research/experiments/{queued.json()['experimentId']}/release",
                headers={
                    "Origin": "https://lab.example",
                    "X-CSRF-Token": login.json()["csrfToken"],
                },
            )
            assert frozen.status_code == 200 and frozen.json()["state"] == "frozen"
            assert released.status_code == 200 and released.json()["state"] == "released"
            still_sealed = client.get(f"/api/v1/research/reports/{report_row.id}")
            assert still_sealed.status_code == 200
            assert still_sealed.json()["sealState"] == "sealed"

            paper = client.post(
                "/api/v1/paper/portfolios",
                headers={key: value for key, value in headers.items() if key != "Idempotency-Key"},
                json={
                    "name": "Owner API replay",
                    "reportId": report_row.id,
                    "windowName": visible_split.window.name,
                    "scenarioName": visible_case.scenario.name,
                },
            )
            assert paper.status_code == 201
            portfolio_id = paper.json()["portfolioId"]
            assert paper.json()["state"] == "paused"
            assert paper.json()["latestBalance"] is None
            assert paper.json()["latestNav"] is None
            started = client.post(
                f"/api/v1/paper/portfolios/{portfolio_id}/start",
                headers={
                    "Origin": "https://lab.example",
                    "X-CSRF-Token": login.json()["csrfToken"],
                },
            )
            assert started.status_code == 200
            assert started.json()["state"] == "running"
            with sessions() as db:
                for _ in range(100):
                    process_paper_batch(
                        db,
                        portfolio_id=portfolio_id,
                        owner_key="owner",
                        limit=50,
                    )
                    stored = db.get(PaperPortfolioRecord, portfolio_id)
                    assert stored is not None
                    if stored.last_event_seq >= stored.replay_event_count:
                        break
            portfolio = client.get(f"/api/v1/paper/portfolios/{portfolio_id}")
            event_page = client.get(f"/api/v1/paper/portfolios/{portfolio_id}/events?limit=10")
            audit_page = client.get(f"/api/v1/paper/portfolios/{portfolio_id}/audit")
            assert portfolio.status_code == 200
            assert portfolio.json()["replayComplete"] is True
            assert portfolio.json()["latestNav"] is not None
            assert event_page.status_code == 200
            assert event_page.json()["source"] == "local_paper"
            assert event_page.json()["items"]
            assert audit_page.status_code == 200
            assert {item["eventType"] for item in audit_page.json()["items"]} >= {
                "created",
                "started",
                "replay_completed",
            }
    finally:
        engine.dispose()
