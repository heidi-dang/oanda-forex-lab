from __future__ import annotations

import multiprocessing
import os
import queue
import socket
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.brokers.oanda_practice_orders import PracticeSubmissionUncertain
from backend.core.config import Settings
from backend.core.identity import practice_control_id, stable_account_hash
from backend.execution.practice import PracticeExecutionService
from backend.risk.engine import RiskEngine, RiskPolicy
from backend.storage.models import Base, PracticeOrderIntent, PracticeRuntimeControl
from tests.conftest import install_external_network_deny
from tests.test_phase4_execution import (
    ACCOUNT_HASH_KEY,
    FAKE_ACCOUNT_ID,
    FAKE_TOKEN,
    NOW,
    OWNER_HASH,
    SESSION_KEY,
    FakeReadClient,
    _empty_state,
)


@dataclass(frozen=True)
class PostgresHarness:
    database_url: str
    schema: str
    engine: Any


@pytest.fixture()
def postgres_harness() -> Iterator[PostgresHarness]:
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is only configured in PostgreSQL CI")

    schema = f"phase4_{uuid.uuid4().hex}"
    admin_engine = create_engine(database_url, pool_pre_ping=True)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
    )
    Base.metadata.create_all(engine)
    try:
        yield PostgresHarness(database_url=database_url, schema=schema, engine=engine)
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


class _UncertainFakeOrderClient:
    test_only_transport = True

    def __init__(
        self,
        events: Any,
        entered: Any | None = None,
        release: Any | None = None,
    ) -> None:
        self.events = events
        self.entered = entered
        self.release = release

    def submit_market_order(self, _instruction: object) -> object:
        self.events.put(("send", os.getpid()))
        if self.entered is not None:
            self.entered.set()
        if self.release is not None and not self.release.wait(timeout=20):
            raise TimeoutError("Synthetic transport gate expired")
        raise PracticeSubmissionUncertain("Synthetic response lost")


def _service(
    database_url: str,
    events: Any,
    *,
    entered: Any | None = None,
    release: Any | None = None,
) -> PracticeExecutionService:
    settings = Settings(
        _env_file=None,
        app_env="test",
        execution_mode="practice",
        broker_order_submission_enabled=True,
        practice_order_submission_approved=True,
        practice_account_is_dedicated=True,
        practice_client_extensions_supported=True,
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
        practice_account_hash_key=ACCOUNT_HASH_KEY,
        database_url=database_url,
        session_secret=SESSION_KEY,
        owner_password_hash=OWNER_HASH,
    )
    return PracticeExecutionService(
        settings,
        order_client=_UncertainFakeOrderClient(events, entered, release),  # type: ignore[arg-type]
        read_client=FakeReadClient([_empty_state()]),  # type: ignore[arg-type]
        risk_engine=RiskEngine(RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")})),
        clock=lambda: NOW,
        allow_test_submission=True,
    )


def _control_id() -> str:
    return practice_control_id(stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY))


def _pg_engine(database_url: str, schema: str) -> Any:
    return create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
    )


def _prepare_armed_account(harness: PostgresHarness, context: Any) -> int:
    events = context.Queue()
    service = _service(harness.database_url, events)
    with Session(harness.engine, expire_on_commit=False) as session:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"
        control = service.arm(session, confirmation="ARM PRACTICE")
        return control.generation


def _submit_worker(
    database_url: str,
    schema: str,
    generation: int,
    barrier: Any,
    events: Any,
    result_queue: Any,
    signal_variant: int = 0,
    entered: Any | None = None,
    release: Any | None = None,
) -> None:
    install_external_network_deny()
    from sqlalchemy.orm import Session

    from tests.test_phase4_execution import _instrument, _risk_snapshot, _signal

    engine = _pg_engine(database_url, schema)
    service = _service(database_url, events, entered=entered, release=release)
    signal = _signal()
    if signal_variant:
        signal = signal.model_copy(update={"strategy_id": f"TEST_{signal_variant}"})
    try:
        barrier.wait(timeout=15)
        with Session(engine, expire_on_commit=False) as session:
            intent = service.submit(
                session,
                signal=signal,
                risk_snapshot=_risk_snapshot(signal, control_generation=generation),
                instrument=_instrument(),
            )
            result_queue.put(("done", intent.id, intent.state, intent.error_code))
    except Exception as exc:
        result_queue.put(("error", os.getpid(), type(exc).__name__))
    finally:
        engine.dispose()


def _pause_worker(
    database_url: str,
    schema: str,
    events: Any,
    result_queue: Any,
    attempted: Any,
) -> None:
    install_external_network_deny()
    engine = _pg_engine(database_url, schema)
    service = _service(database_url, events)
    try:
        with Session(engine, expire_on_commit=False) as session:
            result_queue.put(("pause_attempted", os.getpid()))
            attempted.set()
            control = service.pause(session)
            result_queue.put(("pause_done", control.state, control.latch_reason))
    except Exception as exc:
        result_queue.put(("pause_error", type(exc).__name__))
    finally:
        engine.dispose()


def _start_process(context: Any, target: Any, args: tuple[Any, ...]) -> Any:
    process = context.Process(target=target, args=args)
    process.start()
    return process


def _collect_until_done(
    result_queue: Any,
    count: int,
    processes: tuple[Any, ...],
) -> list[tuple[Any, ...]]:
    messages: list[tuple[Any, ...]] = []
    done = 0
    deadline = time.monotonic() + 25
    while done < count and time.monotonic() < deadline:
        try:
            message = result_queue.get(timeout=0.5)
        except queue.Empty:
            if all(not process.is_alive() for process in processes):
                break
            continue
        messages.append(message)
        if message[0] in {"done", "pause_done"}:
            done += 1
    return messages


def test_test_harness_denies_non_loopback_socket_egress() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client,
        pytest.raises(OSError, match="External network access is disabled"),
    ):
        client.connect(("203.0.113.1", 443))


@pytest.mark.postgres
def test_two_postgres_processes_admit_same_signal_at_most_once(
    postgres_harness: PostgresHarness,
) -> None:
    context = multiprocessing.get_context("spawn")
    generation = _prepare_armed_account(postgres_harness, context)
    results = context.Queue()
    events = results
    barrier = context.Barrier(2)
    args = (
        postgres_harness.database_url,
        postgres_harness.schema,
        generation,
        barrier,
        events,
        results,
    )
    processes = (
        _start_process(context, _submit_worker, args),
        _start_process(context, _submit_worker, args),
    )
    messages = _collect_until_done(results, 2, processes)
    for process in processes:
        process.join(timeout=5)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)

    assert all(process.exitcode == 0 for process in processes), messages
    assert sum(message[0] == "send" for message in messages) == 1
    assert sum(message[0] == "done" for message in messages) == 2
    assert not any(message[0] == "error" for message in messages)
    with Session(postgres_harness.engine) as session:
        intents = list(session.query(PracticeOrderIntent).all())
        control = session.get(PracticeRuntimeControl, _control_id())
    assert len(intents) == 1
    assert intents[0].state == "unknown"
    assert control is not None and control.state == "fault"


@pytest.mark.postgres
def test_pause_waits_for_admitted_send_and_preserves_unknown_fault(
    postgres_harness: PostgresHarness,
) -> None:
    context = multiprocessing.get_context("spawn")
    generation = _prepare_armed_account(postgres_harness, context)
    results = context.Queue()
    events = results
    barrier = context.Barrier(1)
    entered = context.Event()
    release = context.Event()
    attempted = context.Event()
    submit_args = (
        postgres_harness.database_url,
        postgres_harness.schema,
        generation,
        barrier,
        events,
        results,
        0,
        entered,
        release,
    )
    submit_process = _start_process(context, _submit_worker, submit_args)
    assert entered.wait(timeout=15)
    pause_process = _start_process(
        context,
        _pause_worker,
        (
            postgres_harness.database_url,
            postgres_harness.schema,
            events,
            results,
            attempted,
        ),
    )
    try:
        assert attempted.wait(timeout=10)
        # The owner command cannot linearize before an already admitted send.
        time.sleep(0.2)
        pre_release: list[tuple[Any, ...]] = []
        while True:
            try:
                pre_release.append(results.get_nowait())
            except queue.Empty:
                break
        assert not any(message[0] == "pause_done" for message in pre_release)
        assert not release.is_set()
    finally:
        release.set()
    messages = pre_release + _collect_until_done(results, 2, (submit_process, pause_process))
    for process in (submit_process, pause_process):
        process.join(timeout=5)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)

    assert all(process.exitcode == 0 for process in (submit_process, pause_process)), messages
    assert sum(message[0] == "send" for message in messages) == 1
    assert any(message[0] == "pause_done" for message in messages)
    with Session(postgres_harness.engine) as session:
        control = session.get(PracticeRuntimeControl, _control_id())
        intent = session.query(PracticeOrderIntent).one()
    assert control is not None and control.state == "fault"
    assert control.latch_reason == "unknown_submission"
    assert intent.state == "unknown"


@pytest.mark.postgres
def test_lost_advisory_connection_retains_reservation_and_blocks_new_entry(
    postgres_harness: PostgresHarness,
) -> None:
    context = multiprocessing.get_context("spawn")
    generation = _prepare_armed_account(postgres_harness, context)
    results = context.Queue()
    events = results
    entered = context.Event()
    release = context.Event()
    barrier = context.Barrier(1)
    first = _start_process(
        context,
        _submit_worker,
        (
            postgres_harness.database_url,
            postgres_harness.schema,
            generation,
            barrier,
            events,
            results,
            0,
            entered,
            release,
        ),
    )
    try:
        assert entered.wait(timeout=15)
        with postgres_harness.engine.connect() as connection:
            terminated = connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity "
                    "WHERE application_name = :app_name "
                    "AND pid <> pg_backend_pid()"
                ),
                {"app_name": f"oanda-practice-executor-{first.pid}"},
            ).scalar_one()
        assert terminated is True

        second_barrier = context.Barrier(1)
        second = _start_process(
            context,
            _submit_worker,
            (
                postgres_harness.database_url,
                postgres_harness.schema,
                generation,
                second_barrier,
                events,
                results,
                1,
            ),
        )
        second_messages = _collect_until_done(results, 1, (second,))
        second.join(timeout=5)
        if second.is_alive():
            second.terminate()
            second.join(timeout=5)
        assert second.exitcode == 0, second_messages
        assert any(message[0] == "done" and message[2] == "blocked" for message in second_messages)
        assert not any(
            message[0] == "send" and message[1] == second.pid for message in second_messages
        )
    finally:
        release.set()
        first.join(timeout=5)
        if first.is_alive():
            first.terminate()
            first.join(timeout=5)

    first_messages = _collect_until_done(results, 1, (first,))
    assert first.exitcode == 0, first_messages
    assert any(
        message[0] == "error" and message[2] == "PracticeOrderError" for message in first_messages
    )
    recovery_service = _service(postgres_harness.database_url, results)
    with Session(postgres_harness.engine, expire_on_commit=False) as session:
        recovery_service.startup_pause(session)
        control = session.get(PracticeRuntimeControl, _control_id())
        intent = session.query(PracticeOrderIntent).filter_by(state="unknown").one()
    assert control is not None and control.state == "fault"
    assert intent.error_code == "RECOVERED_SUBMISSION_UNKNOWN"
