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

from . import budget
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


def render_recap(db: Session, user: User, today: dt.date) -> tuple[str, str, str]:
    data = budget.load_ledger(db, user.id)
    period = budget.current_period(data, today)
    upcoming = [i for i in period.bills_due_soon if i.date <= today + dt.timedelta(days=7)]
    yesterday = today - dt.timedelta(days=1)
    yesterday_spent = sum(
        (t.amount for t in data.transactions if t.date == yesterday), budget.ZERO
    )
    ctx = {
        "user": user,
        "today": today,
        "period": period,
        "upcoming": upcoming,
        "yesterday_spent": yesterday_spent,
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
