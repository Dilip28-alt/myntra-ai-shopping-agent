"""
Non-blocking background scheduler for Bonus Tasks 5 & 6:
1. Abandoned Cart Reminders — polls every `ABANDONED_CART_POLL_SECONDS` (default 30s)
   and sends a one-time email for carts untouched for `ABANDONED_CART_MINUTES` (default 2 min).
2. Automatic Weekly Store Reports — checks once per hour and sends each store's weekly
   report on Mondays (ISO weekday 1) once per `(store_id, YYYY-Www)` period.

Automatically skipped during pytest runs (`PYTEST_CURRENT_TEST`) so unit/integration
tests remain deterministic and fast.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
import threading

from backend.app.config import get_settings
from backend.app.database import create_session
from backend.app.services.abandoned_cart_service import process_abandoned_cart_reminders
from backend.app.services.weekly_report_service import run_scheduled_weekly_reports

logger = logging.getLogger(__name__)

_stop_event = threading.Event()
_scheduler_thread: threading.Thread | None = None


def _scheduler_loop() -> None:
    settings = get_settings()
    poll_seconds = settings.abandoned_cart_poll_seconds
    last_weekly_check_hour: tuple[int, int, int, int] | None = None

    logger.info(
        "Background bonus scheduler started (abandoned_cart_minutes=%sm, poll=%ss).",
        settings.abandoned_cart_minutes,
        poll_seconds,
    )

    while not _stop_event.wait(poll_seconds):
        try:
            with create_session() as db:
                res = process_abandoned_cart_reminders(db)
                if res["reminders_sent"] > 0:
                    logger.info(
                        "Abandoned cart scheduler sent %s reminder(s).",
                        res["reminders_sent"],
                    )
        except Exception:
            logger.exception("Background abandoned cart reminder pass failed.")

        now = datetime.now(timezone.utc)
        hour_key = (now.year, now.month, now.day, now.hour)
        # Run automatic weekly store report check once per hour on Mondays (UTC)
        if now.isoweekday() == 1 and last_weekly_check_hour != hour_key:
            last_weekly_check_hour = hour_key
            try:
                with create_session() as db:
                    wres = run_scheduled_weekly_reports(db, now_utc=now)
                    if wres["reports_sent"] > 0:
                        logger.info(
                            "Weekly store report scheduler sent %s report(s) for %s.",
                            wres["reports_sent"],
                            wres["period_key"],
                        )
            except Exception:
                logger.exception("Background weekly store report pass failed.")


def start_bonus_schedulers() -> None:
    global _scheduler_thread
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    if _scheduler_thread is not None and _scheduler_thread.is_alive():
        return
    _stop_event.clear()
    _scheduler_thread = threading.Thread(
        target=_scheduler_loop,
        name="myntra-bonus-schedulers",
        daemon=True,
    )
    _scheduler_thread.start()


def stop_bonus_schedulers() -> None:
    _stop_event.set()
