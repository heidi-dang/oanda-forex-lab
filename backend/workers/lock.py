"""PostgreSQL advisory lock for the single simulation worker process."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

SIMULATION_WORKER_LOCK_KEY = 0x4F414E4441574B52


class WorkerLockError(RuntimeError):
    """The worker could not safely acquire or verify its process lock."""


class WorkerAlreadyRunning(WorkerLockError):
    """Another process already owns the simulation worker lock."""


class WorkerLease:
    """Hold a session-scoped advisory lock on one dedicated DB connection."""

    def __init__(self, connection: Connection, *, lock_key: int) -> None:
        self._connection = connection
        self._lock_key = lock_key
        self._released = False

    @classmethod
    def try_acquire(
        cls, engine: Engine, *, lock_key: int = SIMULATION_WORKER_LOCK_KEY
    ) -> WorkerLease | None:
        if engine.dialect.name != "postgresql":
            raise WorkerLockError("Simulation worker supervision requires PostgreSQL")
        connection: Connection | None = None
        try:
            connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            acquired = bool(
                connection.execute(
                    text("SELECT pg_try_advisory_lock(:lock_key)"),
                    {"lock_key": lock_key},
                ).scalar_one()
            )
        except SQLAlchemyError:
            if connection is not None:
                connection.invalidate()
                connection.close()
            raise WorkerLockError("Could not acquire the simulation worker lock") from None
        if not acquired:
            assert connection is not None
            connection.close()
            return None
        assert connection is not None
        return cls(connection, lock_key=lock_key)

    def is_healthy(self) -> bool:
        """Verify the dedicated lock connection remains usable."""
        if self._released or self._connection.closed or self._connection.invalidated:
            return False
        try:
            self._connection.execute(text("SELECT 1")).scalar_one()
        except SQLAlchemyError:
            self._connection.invalidate()
            return False
        return True

    def release(self) -> bool:
        """Release the lock before returning its connection to the pool."""
        if self._released:
            return False
        released = False
        try:
            if not self._connection.closed and not self._connection.invalidated:
                released = bool(
                    self._connection.execute(
                        text("SELECT pg_advisory_unlock(:lock_key)"),
                        {"lock_key": self._lock_key},
                    ).scalar_one()
                )
        except SQLAlchemyError:
            self._connection.invalidate()
        finally:
            self._released = True
            self._connection.close()
        return released

    def __enter__(self) -> WorkerLease:
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def simulation_worker_is_active(
    engine: Engine | None, *, lock_key: int = SIMULATION_WORKER_LOCK_KEY
) -> bool:
    """Check for another session holding the worker lock without retaining it."""
    if engine is None or engine.dialect.name != "postgresql":
        return False
    connection: Connection | None = None
    acquired = False
    try:
        connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        acquired = bool(
            connection.execute(
                text("SELECT pg_try_advisory_lock(:lock_key)"),
                {"lock_key": lock_key},
            ).scalar_one()
        )
        if not acquired:
            return True
        released = bool(
            connection.execute(
                text("SELECT pg_advisory_unlock(:lock_key)"),
                {"lock_key": lock_key},
            ).scalar_one()
        )
        acquired = False
        if not released:
            connection.invalidate()
        return False
    except SQLAlchemyError:
        if connection is not None:
            connection.invalidate()
        return False
    finally:
        if (
            acquired
            and connection is not None
            and not connection.closed
            and not connection.invalidated
        ):
            try:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": lock_key},
                )
            except SQLAlchemyError:
                connection.invalidate()
        if connection is not None:
            connection.close()
