"""Resumable local-paper report replay worker."""

from __future__ import annotations

from threading import Event
from time import monotonic

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.paper.service import process_paper_batch
from backend.storage.models import PaperPortfolioRecord


def run_paper_worker(sessions: sessionmaker[Session], *, shutdown: Event) -> None:
    """Resume running paper replays after restarts; never calls a broker."""
    while not shutdown.is_set():
        try:
            with sessions() as db:
                portfolio_id = db.scalar(
                    select(PaperPortfolioRecord.id)
                    .where(
                        PaperPortfolioRecord.execution_mode == "simulation",
                        PaperPortfolioRecord.state == "running",
                    )
                    .order_by(PaperPortfolioRecord.updated_at, PaperPortfolioRecord.id)
                    .limit(1)
                )
            if portfolio_id is None:
                shutdown.wait(1)
                continue
            started = monotonic()
            with sessions() as db:
                process_paper_batch(db, portfolio_id=portfolio_id)
            if monotonic() - started < 0.05:
                shutdown.wait(0.1)
        except Exception:
            # Keep diagnostics free of user inputs and report contents.
            shutdown.wait(1)
