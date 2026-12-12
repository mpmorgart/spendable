"""Email scheduler (daily recap, weekly and monthly summaries, alerts). Runs as its own container: python -m app.scheduler

Every few minutes it checks each user who opted in. When the user's local time
has reached their chosen hour and they haven't had today's email, it is sent.
`last_email_date` is updated only after a successful send, so a scheduler
restart or SMTP outage never skips or duplicates a day.
"""
from __future__ import annotations

import datetime as dt
import logging
import signal
import sys
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import select

from .config import get_settings
from .db import SessionLocal
from .emailer import send_recap, send_summary, smtp_configured
from .models import User
from .startup import init_db

log = logging.getLogger("finance_tracker.scheduler")


def run_once(now_utc: dt.datetime | None = None) -> int:
    """Send whatever is due for each user at or after their chosen hour: the daily
    recap, the weekly summary (Mondays), the monthly review (the 1st) and, on days
    without a daily recap, an alert email if something needs attention. Each kind
    keeps its own last-sent date, updated only after a successful send."""
    if not smtp_configured():
        log.warning("SMTP not configured; skipping emails")
        return 0
    now_utc = now_utc or dt.datetime.now(dt.UTC)
    sent = 0
    with SessionLocal() as db:
        for user in db.scalars(select(User).where(User.is_active.is_(True))):
            try:
                local = now_utc.astimezone(ZoneInfo(user.timezone or "UTC"))
            except Exception:  # noqa: BLE001
                local = now_utc
            today = local.date()
            if local.hour < user.email_hour:
                continue
            jobs = []
            if user.daily_email and user.last_email_date != today:
                jobs.append(("daily", "last_email_date"))
            if user.weekly_email and today.weekday() == 0 and user.last_weekly_date != today:
                jobs.append(("weekly", "last_weekly_date"))
            if user.monthly_email and today.day == 1 and user.last_monthly_date != today:
                jobs.append(("monthly", "last_monthly_date"))
            if user.alert_email and not user.daily_email and user.last_alert_date != today:
                jobs.append(("alerts", "last_alert_date"))
            for kind, field in jobs:
                try:
                    if kind == "daily":
                        send_recap(db, user, today)
                        did_send = True
                    else:
                        did_send = send_summary(db, user, today, kind)
                    setattr(user, field, today)  # also when an alert email had nothing to say
                    db.commit()
                    sent += int(did_send)
                    if did_send:
                        log.info("Sent %s email to user id=%s", kind, user.id)
                except Exception:  # noqa: BLE001
                    db.rollback()
                    log.exception("Failed to send %s email to user id=%s", kind, user.id)
    return sent


def snapshot_net_worth(now_utc: dt.datetime | None = None) -> int:
    """Record each user's net worth for their local today, so the chart fills in
    even on days nobody opens the app."""
    from .trends import record_snapshot

    now_utc = now_utc or dt.datetime.now(dt.UTC)
    n = 0
    with SessionLocal() as db:
        for user in db.scalars(select(User).where(User.is_active.is_(True))):
            try:
                today = now_utc.astimezone(ZoneInfo(user.timezone or "UTC")).date()
            except Exception:  # noqa: BLE001
                today = now_utc.date()
            try:
                if record_snapshot(db, user.id, today) is not None:
                    n += 1
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                log.exception("Net worth snapshot failed for user id=%s", user.id)
    return n


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()
    interval = get_settings().email_check_interval_minutes
    sched = BlockingScheduler(timezone="UTC")
    sched.add_job(run_once, "interval", minutes=interval, next_run_time=dt.datetime.now(dt.UTC),
                  max_instances=1, coalesce=True)
    sched.add_job(snapshot_net_worth, "interval", hours=6, next_run_time=dt.datetime.now(dt.UTC),
                  max_instances=1, coalesce=True)
    signal.signal(signal.SIGTERM, lambda *_: (sched.shutdown(wait=False), sys.exit(0)))
    log.info("Scheduler started; checking every %s minutes", interval)
    sched.start()


if __name__ == "__main__":
    main()
