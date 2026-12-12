"""SMTP delivery and the daily budget recap email."""
from __future__ import annotations

import datetime as dt
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy.orm import Session

from . import alerts, budget
from .charts import allocation_items
from .config import get_settings
from .models import User

log = logging.getLogger("finance_tracker.email")

_env = Environment(
    loader=FileSystemLoader(str(__import__("pathlib").Path(__file__).parent / "templates" / "email")),
    autoescape=select_autoescape(["html"]),
)
_env.filters["money"] = lambda v: f"${v:,.2f}" if v >= 0 else f"-${-v:,.2f}"


class EmailNotConfigured(Exception):
    pass


def smtp_configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_from)


def send_email(to: str, subject: str, text: str, html: str | None = None) -> None:
    s = get_settings()
    if not smtp_configured():
        raise EmailNotConfigured("SMTP is not configured (set FT_SMTP_HOST and FT_SMTP_FROM).")
    if "\n" in to or "\r" in to or "\n" in subject or "\r" in subject:
        raise ValueError("Header injection attempt blocked")

    msg = EmailMessage()
    msg["From"] = s.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s.smtp_from.split("@")[-1].strip(">") or None)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    if s.smtp_security == "ssl":
        server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout, context=context)
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout)
    with server:
        server.ehlo()
        if s.smtp_security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if s.smtp_username:
            server.login(s.smtp_username, s.smtp_password)
        server.send_message(msg)


# Email clients don't support CSS variables or SVG, so the chart colors are
# written out here. They match the light palette in static/style.css.
ALLOC_COLORS = {"bills": "#ff9500", "debts": "#ff2d55", "spend": "#007aff", "save": "#30b0c7", "rest": "#c7c7cc"}


def _allocation_bar(period: budget.Period) -> list[dict]:
    """Where this paycheck goes, as widths for a stacked bar drawn with table cells."""
    items = [(label, value, ALLOC_COLORS[key]) for label, value, key in allocation_items(period) if value > 0]
    total = sum((v for _, v, _ in items), budget.ZERO)
    if total <= 0:
        return []
    return [
        {"label": label, "value": value, "color": color, "pct": max(round(float(value / total * 100)), 1)}
        for label, value, color in items
    ]


def _envelopes(period: budget.Period) -> list[dict]:
    out = []
    for c in period.categories:
        if c.kind != "spending":
            continue
        pct = float(c.spent / c.allocated * 100) if c.allocated > 0 else (100.0 if c.spent > 0 else 0.0)
        out.append({"name": c.name, "spent": c.spent, "allocated": c.allocated, "remaining": c.remaining,
                    "pct": min(max(round(pct), 0), 100), "over": c.remaining < 0})
    return out


def _period_pct(period: budget.Period, today: dt.date) -> int:
    days = (period.end - period.start).days + 1
    return min(max(round(((today - period.start).days + 1) / days * 100), 2), 100) if days > 0 else 100


def render_recap(db: Session, user: User, today: dt.date) -> tuple[str, str, str]:
    data = budget.load_ledger(db, user.id)
    period = budget.current_period(data, today)
    upcoming = [i for i in period.bills_due_soon if i.date <= today + dt.timedelta(days=7)]
    yesterday = today - dt.timedelta(days=1)
    yesterday_spent = sum(
        (t.amount for t in data.transactions if t.date == yesterday), budget.ZERO
    )
    ctx = {
        "alloc": _allocation_bar(period),
        "envelopes": _envelopes(period),
        "period_pct": _period_pct(period, today),
        "yesterday": yesterday,
        "user": user,
        "today": today,
        "period": period,
        "upcoming": upcoming,
        "yesterday_spent": yesterday_spent,
        "alerts": alerts.for_ledger(data, today, period),
        "base_url": get_settings().base_url.rstrip("/"),
        "app_name": get_settings().app_name,
    }
    available = period.available_to_spend
    amount = f"${available:,.2f}" if available >= 0 else f"-${-available:,.2f}"
    subject = f"Budget recap for {today:%a %b %d}: {amount} available to spend"
    return subject, _env.get_template("recap.txt").render(**ctx), _env.get_template("recap.html").render(**ctx)


def send_recap(db: Session, user: User, today: dt.date) -> None:
    subject, text, html = render_recap(db, user, today)
    send_email(user.email, subject, text, html)


SUMMARY_KINDS = ("weekly", "monthly", "alerts")


def render_summary(db: Session, user: User, today: dt.date, kind: str) -> tuple[str, str, str] | None:
    """Weekly or monthly summary, or the alerts-only email (None when there's nothing to say)."""
    from . import summaries

    if kind == "weekly":
        built = summaries.weekly(db, user, today)
    elif kind == "monthly":
        built = summaries.monthly(db, user, today)
    else:
        built = summaries.alert_email(db, user, today)
    if built is None:
        return None
    subject, ctx = built
    ctx.update(base_url=get_settings().base_url.rstrip("/"), app_name=get_settings().app_name)
    return subject, _env.get_template("summary.txt").render(**ctx), _env.get_template("summary.html").render(**ctx)


def send_summary(db: Session, user: User, today: dt.date, kind: str) -> bool:
    built = render_summary(db, user, today, kind)
    if built is None:
        return False
    subject, text, html = built
    send_email(user.email, subject, text, html)
    return True
