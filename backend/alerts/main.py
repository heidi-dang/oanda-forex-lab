"""Run the isolated safety-alert monitor or send an explicit verification email."""

from __future__ import annotations

import argparse
import logging
import signal
from threading import Event

from backend.alerts.config import load_alert_monitor_configuration
from backend.alerts.delivery import dispatch_one, enqueue_delivery_test
from backend.alerts.monitor import run_alert_monitor
from backend.storage.database import create_database_engine_from_url

logger = logging.getLogger("backend.alerts")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--send-test",
        action="store_true",
        help="Send one owner-requested verification email using configured Resend settings.",
    )
    args = parser.parse_args()
    try:
        configuration = load_alert_monitor_configuration()
    except Exception:
        logger.error("Alert monitor configuration is incomplete or invalid")
        return 2

    if (
        configuration.execution_mode != "simulation"
        or configuration.trading_startup_state != "paused"
        or configuration.broker_order_submission_enabled
    ):
        logger.error("Alert monitor requires paused simulation mode")
        return 2
    if not configuration.alert_delivery_configured:
        logger.error("Alert delivery is disabled or incomplete")
        return 2

    engine = create_database_engine_from_url(configuration.database_url)
    try:
        if args.send_test:
            event_id = enqueue_delivery_test(engine)
            result = dispatch_one(engine, configuration)
            if result.event_id == event_id and result.delivery_state == "delivered":
                logger.info("Alert delivery verification was accepted by the provider")
                return 0
            logger.error(
                "Alert delivery verification did not complete: %s",
                result.error_code or result.delivery_state,
            )
            return 2

        shutdown = Event()
        signal.signal(signal.SIGINT, lambda *_args: shutdown.set())
        signal.signal(signal.SIGTERM, lambda *_args: shutdown.set())
        logger.info("Safety-alert monitor started")
        run_alert_monitor(configuration, engine, shutdown)
        logger.info("Safety-alert monitor stopped")
        return 0
    except Exception:
        logger.error("Safety-alert monitor stopped safely")
        return 2
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
