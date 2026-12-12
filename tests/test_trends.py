"""Spending trends and net worth."""
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace as NS

from sqlalchemy import select

from app import trends
from tests.conftest import csrf, login, make_user

D = dt.date


def _t(day, amount, cat=1):
    return NS(date=day, amount=Decimal(amount), category_id=cat)


def test_monthly_totals_average_and_pace():
    today = D(2026, 6, 10)
    txns = [_t(D(2026, 3, 5), "300"), _t(D(2026, 4, 5), "400"), _t(D(2026, 5, 5), "500"),
            _t(D(2026, 6, 2), "200"), _t(D(2026, 6, 8), "100", cat=2),
            _t(D(2025, 1, 1), "999"),        # older than 12 months: ignored
            _t(D(2026, 6, 20), "50")]        # in the future: ignored
    t = trends.spending_trends(txns, {1: "Food", 2: "Fun"}, {1: "c1", 2: "c2"}, today)
    assert len(t.months) == 12 and t.months[-1].current and t.months[-1].start == D(2026, 6, 1)
    assert t.months[-1].total == Decimal("300.00")
    assert t.average == Decimal("400.00")             # empty months don't drag the average down
    assert t.pace == Decimal("900.00")                # 300 in 10 days of a 30-day month
    assert t.months[-2].h == 100 and t.months[-1].h == 60   # scaled to the tallest month (500)
    food = next(c for c in t.categories if c.name == "Food")
    assert food.this_month == Decimal("200.00") and food.average == Decimal("400.00") and food.change == -200
    assert any("more than your usual" in i for i in t.insights)


def test_net_worth_and_history():
    accts = [NS(balance=Decimal("5000"), kind="asset", active=True),
             NS(balance=Decimal("250000"), kind="asset", active=True),
             NS(balance=Decimal("180000"), kind="liability", active=True),
             NS(balance=Decimal("9"), kind="asset", active=False)]
    debts = [NS(balance=Decimal("3000"), active=True), NS(balance=Decimal("50"), active=False)]
    nw = trends.net_worth(accts, debts)
    assert (nw.assets, nw.liabilities, nw.debts, nw.net) == (255000, 183000, 3000, 72000)

    snaps = [NS(day=D(2026, 1, 1), assets=Decimal(100), liabilities=Decimal(300)),
             NS(day=D(2026, 3, 1), assets=Decimal(400), liabilities=Decimal(200))]
    line = trends.history_line(snaps, D(2026, 3, 2))
    assert [p.value for p in line["points"]] == [-200, 200]
    assert line["points"][0].x == 0 and line["points"][1].x == 100
    assert line["zero"] is not None and line["change"] == 400
    assert trends.history_line(snaps[:1], D(2026, 3, 2))["points"] == []


def test_pages(client):
    uid = make_user("n@example.com")
    login(client, "n@example.com")
    t = csrf(client)
    assert "Log some expenses" in client.get("/trends").text
    client.post("/transactions/new", data={"csrf_token": t, "amount": "12", "description": "Lunch",
                "date": dt.date.today().isoformat()})
    page = client.get("/trends").text
    assert "Spending by month" in page and 'data-tip="' in page and "Show as table" in page

    client.post("/accounts/new", data={"csrf_token": t, "name": "Checking", "kind": "asset", "type": "cash",
                "balance": "2,500", "active": "on"})
    client.post("/debts/new", data={"csrf_token": t, "name": "Card", "balance": "500", "apr": "20",
                "min_payment": "25", "next_due": dt.date.today().isoformat(), "active": "on"})
    page = client.get("/accounts").text
    assert "$2,000.00" in page and "From your Debts page" in page
    r = client.post("/accounts/new", data={"csrf_token": t, "name": "Bad", "kind": "both", "type": "cash",
                    "balance": "1", "active": "on"})
    assert r.status_code == 400

    from app.db import SessionLocal
    from app.models import NetWorthSnapshot

    client.get("/accounts")      # visiting again updates today's row rather than adding one
    with SessionLocal() as db:
        snaps = list(db.scalars(select(NetWorthSnapshot).where(NetWorthSnapshot.owner_id == uid)))
        assert len(snaps) == 1 and snaps[0].assets - snaps[0].liabilities == Decimal("2000")


def test_scheduler_snapshot(app_env):
    from app.db import SessionLocal
    from app.models import Account, NetWorthSnapshot
    from app.scheduler import snapshot_net_worth

    uid = make_user("s@example.com")
    make_user("empty@example.com")
    with SessionLocal() as db:
        db.add(Account(owner_id=uid, name="Savings", kind="asset", type="savings", balance=Decimal(10), active=True))
        db.commit()
    assert snapshot_net_worth() == 1          # users with nothing to track are skipped
    with SessionLocal() as db:
        assert len(list(db.scalars(select(NetWorthSnapshot)))) == 1
