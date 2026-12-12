"""Marking bills paid, debt payments made and paychecks received."""
import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from tests.conftest import csrf, login, make_user


def _setup(client):
    uid = make_user("p@example.com")
    login(client, "p@example.com")
    t = csrf(client)
    today = dt.date.today()
    client.post("/paychecks/new", data={"csrf_token": t, "name": "Job", "amount": "2000", "frequency": "biweekly",
                "start_date": today.isoformat(), "variable": "on", "active": "on"})
    client.post("/bills/new", data={"csrf_token": t, "name": "Power", "amount": "80", "frequency": "monthly",
                "next_due": today.isoformat(), "active": "on"})
    client.post("/debts/new", data={"csrf_token": t, "name": "Card", "balance": "1200", "apr": "12",
                "min_payment": "100", "next_due": today.isoformat(), "active": "on"})
    from app.db import SessionLocal
    from app.models import Bill, Debt, Paycheck

    with SessionLocal() as db:
        ids = {m.__name__: db.scalar(select(m.id).where(m.owner_id == uid)) for m in (Bill, Debt, Paycheck)}
    return uid, t, today, ids


def _debt_balance(debt_id):
    from app.db import SessionLocal
    from app.models import Debt

    with SessionLocal() as db:
        return db.get(Debt, debt_id).balance


def test_toggle_bill_and_debt(client):
    uid, t, today, ids = _setup(client)
    due = today.isoformat()
    r = client.post("/done/toggle", data={"csrf_token": t, "kind": "bill", "ref": ids["Bill"], "due": due},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/").text
    assert "1 of 2 paid" in page

    client.post("/done/toggle", data={"csrf_token": t, "kind": "debt", "ref": ids["Debt"], "due": due})
    assert _debt_balance(ids["Debt"]) == Decimal("1112.00")   # 100 paid - 12 interest
    client.post("/done/toggle", data={"csrf_token": t, "kind": "debt", "ref": ids["Debt"], "due": due})
    assert _debt_balance(ids["Debt"]) == Decimal("1200.00")   # un-marking restores it


def test_actual_amounts(client):
    uid, t, today, ids = _setup(client)
    due = today.isoformat()
    form = client.get(f"/done?kind=bill&ref={ids['Bill']}&due={due}")
    assert form.status_code == 200 and "Bill paid" in form.text
    client.post("/done", data={"csrf_token": t, "kind": "bill", "ref": ids["Bill"], "due": due,
                "amount": "96.40", "done_on": due, "note": "winter"})
    client.post("/done", data={"csrf_token": t, "kind": "income", "ref": ids["Paycheck"], "due": due,
                "amount": "2,310.55", "done_on": due})
    page = client.get("/").text
    assert "$2,310.55" in page and "$96.40" in page
    bad = client.post("/done", data={"csrf_token": t, "kind": "bill", "ref": ids["Bill"], "due": due,
                      "amount": "lots", "done_on": due})
    assert bad.status_code == 400


def test_forged_records_rejected(client):
    uid, t, today, ids = _setup(client)
    off_schedule = (today + dt.timedelta(days=3)).isoformat()
    assert client.post("/done/toggle", data={"csrf_token": t, "kind": "bill", "ref": ids["Bill"],
                       "due": off_schedule}).status_code == 404
    assert client.post("/done/toggle", data={"csrf_token": t, "kind": "nope", "ref": ids["Bill"],
                       "due": today.isoformat()}).status_code == 404
    assert client.post("/done/toggle", data={"kind": "bill", "ref": ids["Bill"],
                       "due": today.isoformat()}).status_code == 400  # no CSRF token

    make_user("other@example.com")
    login(client, "other@example.com")
    t2 = csrf(client)
    assert client.post("/done/toggle", data={"csrf_token": t2, "kind": "bill", "ref": ids["Bill"],
                       "due": today.isoformat()}).status_code == 404  # someone else's bill


def test_deleting_item_removes_records(client):
    uid, t, today, ids = _setup(client)
    client.post("/done/toggle", data={"csrf_token": t, "kind": "bill", "ref": ids["Bill"], "due": today.isoformat()})
    client.post(f"/bills/{ids['Bill']}/delete", data={"csrf_token": t})
    from app.db import SessionLocal
    from app.models import Occurrence

    with SessionLocal() as db:
        assert db.scalars(select(Occurrence)).all() == []


def test_rollover_switch_records_start(client):
    uid = make_user("r@example.com")
    login(client, "r@example.com")
    t = csrf(client)
    client.post("/categories/new", data={"csrf_token": t, "name": "Food", "kind": "spending", "alloc_type": "fixed",
                "alloc_value": "200", "rollover": "on", "active": "on"})
    from app.db import SessionLocal
    from app.models import Category

    with SessionLocal() as db:
        cat = db.scalar(select(Category).where(Category.owner_id == uid))
        assert cat.rollover and cat.rollover_since is not None
    assert "rolls over" in client.get("/categories").text


def test_checklist_forms_carry_csrf_token(client):
    import re

    _setup(client)
    page = client.get("/").text
    forms = re.findall(r'action="/done/toggle".*?name="csrf_token" value="([^"]*)"', page, re.S)
    assert forms and all(forms), "every check button must post a CSRF token"
