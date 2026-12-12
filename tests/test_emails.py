"""Alerts, weekly/monthly summaries and the alerts-only email."""
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace as NS

from app import alerts, budget
from app.budget import LedgerData
from tests.conftest import make_user

D = dt.date


def _data(**kw):
    base = dict(paychecks=[], bills=[], debts=[], categories=[], transactions=[])
    base.update(kw)
    return LedgerData(**base)


def test_alerts():
    pay = NS(id=1, name="Job", amount=Decimal("1000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True, variable=False)
    rent = NS(id=1, name="Rent", amount=Decimal("300"), frequency="monthly", next_due=D(2026, 3, 7),
              autopay=False, active=True)
    phone = NS(id=2, name="Phone", amount=Decimal("40"), frequency="monthly", next_due=D(2026, 3, 9),
               autopay=False, active=True)
    power = NS(id=3, name="Power", amount=Decimal("60"), frequency="monthly", next_due=D(2026, 3, 9),
               autopay=True, active=True)
    food = NS(id=7, name="Food", kind="spending", alloc_type="fixed", alloc_value=Decimal("100"), active=True,
              rollover=False, rollover_since=None)
    txns = [NS(id=1, date=D(2026, 3, 7), amount=Decimal("450"), category_id=7)]
    data = _data(paychecks=[pay], bills=[rent, phone, power], categories=[food], transactions=txns)
    today = D(2026, 3, 8)
    found = alerts.compute(budget.current_period(data, today), today)
    titles = [a.title for a in found]
    assert "Spending is ahead of pace" in titles          # 450 of 600 used, 3 of 14 days gone
    assert "Food is over budget" in titles
    assert "Rent is past due" in titles
    assert "Phone is due tomorrow" in titles
    assert "Power is due tomorrow" not in titles          # autopay: nothing to do
    assert len({a.key for a in found}) == len(found)


def _setup_user(**fields):
    from app.db import SessionLocal
    from app.models import Bill, Category, Occurrence, Transaction, User

    uid = make_user(f"{len(fields)}-{'-'.join(sorted(fields))}@example.com")
    with SessionLocal() as db:
        u = db.get(User, uid)
        u.email_hour, u.timezone = 7, "UTC"
        for k, v in fields.items():
            setattr(u, k, v)
        cat = Category(owner_id=uid, name="Groceries", kind="spending", alloc_type="fixed",
                       alloc_value=Decimal("200"), active=True)
        db.add(cat)
        db.flush()
        for day, amt in ((D(2026, 5, 3), "80"), (D(2026, 5, 27), "120.50"), (D(2026, 5, 30), "45")):
            db.add(Transaction(owner_id=uid, category_id=cat.id, date=day, amount=Decimal(amt),
                               description=f"Store {amt}", tax_line="supplies" if amt == "45" else None))
        bill = Bill(owner_id=uid, name="Internet", amount=Decimal("70"), frequency="monthly",
                    next_due=D(2026, 5, 20), autopay=False, active=True)
        db.add(bill)
        db.flush()
        # April's bill was marked paid, so a missed May payment is worth an alert.
        db.add(Occurrence(owner_id=uid, kind="bill", ref_id=bill.id, due_date=D(2026, 4, 20), amount=Decimal("70"),
                          done_on=D(2026, 4, 20)))
        db.commit()
    return uid


def test_scheduler_sends_each_kind_once(app_env, monkeypatch):
    from app import config, scheduler

    monkeypatch.setenv("FT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("FT_SMTP_FROM", "budget@example.com")
    config.get_settings.cache_clear()
    sent = []
    monkeypatch.setattr("app.emailer.send_email", lambda to, subject, text, html=None: sent.append((subject, text, html)))
    _setup_user(daily_email=True, weekly_email=True, monthly_email=True)
    _setup_user(daily_email=False, alert_email=True)
    monday_first = dt.datetime(2026, 6, 1, 8, 0, tzinfo=dt.UTC)     # a Monday and the 1st
    assert scheduler.run_once(monday_first) == 4
    assert scheduler.run_once(monday_first) == 0
    subjects = [s for s, _, _ in sent]
    assert any("available to spend" in s for s in subjects)
    weekly = next(x for x in sent if x[0].startswith("Your week"))
    assert "$165.50" in weekly[0] and "Groceries" in weekly[2] and "Biggest expenses" in weekly[2]
    monthly = next(x for x in sent if "in review" in x[0])
    assert monthly[0].startswith("May in review") and "Business expenses: $45.00" in monthly[1]
    assert "Internet" in monthly[2] or "$70.00" in monthly[2]
    alert = next(x for x in sent if not x[0].startswith(("Budget recap", "Your week", "May in review")))
    assert "Internet is past due" in alert[1] and "(+" in alert[0]   # Internet was due May 20, not marked paid

    # The next day: daily recap again, no summaries; alerts at most once a day.
    tuesday = dt.datetime(2026, 6, 2, 9, 0, tzinfo=dt.UTC)
    sent.clear()
    assert scheduler.run_once(tuesday) == 2
    assert {s.split(":")[0] for s, _, _ in sent} >= {"Budget recap for Tue Jun 02"}


def test_test_buttons(client, monkeypatch):
    from app import config
    from tests.conftest import csrf, login

    monkeypatch.setenv("FT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("FT_SMTP_FROM", "budget@example.com")
    config.get_settings.cache_clear()
    sent = []
    monkeypatch.setattr("app.emailer.send_email", lambda to, subject, text, html=None: sent.append(subject))
    make_user("b@example.com")
    login(client, "b@example.com")
    t = csrf(client)
    client.post("/account/profile", data={"csrf_token": t, "display_name": "B", "timezone": "UTC",
                "email_hour": "7", "weekly_email": "on", "alert_email": "on"})
    page = client.get("/account").text
    assert 'name="weekly_email" checked' in page and 'name="alert_email" checked' in page
    assert 'name="monthly_email" >' in page or 'name="monthly_email"  >' in page or "monthly_email\" >" in page
    client.post("/account/email/test", data={"csrf_token": t, "kind": "weekly"})
    client.post("/account/email/test", data={"csrf_token": t, "kind": "monthly"})
    assert sent[0].startswith("Your week") and "in review" in sent[1]
