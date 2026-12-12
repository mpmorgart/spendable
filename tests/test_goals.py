"""Savings goals, subscriptions and the debt what-if card."""
import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from tests.conftest import csrf, login, make_user


def _goal_id(uid):
    from app.db import SessionLocal
    from app.models import Goal

    with SessionLocal() as db:
        return db.scalar(select(Goal.id).where(Goal.owner_id == uid))


def _saved(goal_id):
    from app.db import SessionLocal
    from app.models import Goal

    with SessionLocal() as db:
        return db.get(Goal, goal_id).saved


def test_goal_crud_and_add_money(client):
    uid = make_user("g@example.com")
    login(client, "g@example.com")
    t = csrf(client)
    r = client.post("/goals/new", data={"csrf_token": t, "name": "Emergency fund", "target": "3000",
                    "saved": "", "active": "on"}, follow_redirects=False)
    assert r.status_code == 303
    gid = _goal_id(uid)
    assert _saved(gid) == Decimal("0")
    page = client.get("/goals").text
    assert "Emergency fund" in page and "$0.00" in page

    client.post(f"/goals/{gid}/add", data={"csrf_token": t, "direction": "add", "amount": "250"})
    assert _saved(gid) == Decimal("250.00")
    r = client.post(f"/goals/{gid}/add", data={"csrf_token": t, "direction": "take", "amount": "300"})
    assert r.status_code == 400 and "at most $250.00" in r.text
    client.post(f"/goals/{gid}/add", data={"csrf_token": t, "direction": "take", "amount": "50"})
    assert _saved(gid) == Decimal("200.00")
    assert "Savings goals" in client.get("/").text

    # Zero target is refused.
    r = client.post("/goals/new", data={"csrf_token": t, "name": "Nothing", "target": "0", "active": "on"})
    assert r.status_code == 400


def test_goal_links_envelope_and_rollover(client):
    uid = make_user("h@example.com")
    login(client, "h@example.com")
    t = csrf(client)
    today = dt.date.today()
    client.post("/paychecks/new", data={"csrf_token": t, "name": "Job", "amount": "2000", "frequency": "biweekly",
                "start_date": today.isoformat(), "active": "on"})
    client.post("/categories/new", data={"csrf_token": t, "name": "Vacation", "kind": "savings",
                "alloc_type": "fixed", "alloc_value": "150", "active": "on"})
    from app.db import SessionLocal
    from app.models import Category, Goal

    with SessionLocal() as db:
        cid = db.scalar(select(Category.id).where(Category.owner_id == uid))
    client.post("/goals/new", data={"csrf_token": t, "name": "Hawaii", "target": "1500", "category_id": str(cid),
                "active": "on"})
    gid = _goal_id(uid)
    with SessionLocal() as db:
        assert db.get(Goal, gid).funded_since is not None
    assert "$150.00 from Vacation" in client.get("/goals").text

    # A spending envelope can send leftovers to the goal...
    client.post("/categories/new", data={"csrf_token": t, "name": "Dining", "kind": "spending", "alloc_type": "fixed",
                "alloc_value": "100", "rollover": "on", "rollover_goal_id": str(gid), "active": "on"})
    assert "leftovers to Hawaii" in client.get("/categories").text
    # ...but never to someone else's goal.
    other = make_user("i@example.com")
    with SessionLocal() as db:
        db.add(Goal(owner_id=other, name="Theirs", target=Decimal("10"), saved=Decimal("0"), active=True))
        db.commit()
        foreign = db.scalar(select(Goal.id).where(Goal.owner_id == other))
    r = client.post("/categories/new", data={"csrf_token": t, "name": "Sneaky", "kind": "spending",
                    "alloc_type": "fixed", "alloc_value": "1", "rollover": "on", "rollover_goal_id": str(foreign),
                    "active": "on"})
    assert r.status_code == 400 and "Invalid goal" in r.text
    assert client.get(f"/goals/{foreign}/add").status_code == 404
    r = client.post(f"/goals/{foreign}/add", data={"csrf_token": t, "amount": "5"})
    assert r.status_code == 404

    # Deleting the goal unhooks the envelope.
    client.post(f"/goals/{gid}/delete", data={"csrf_token": t})
    with SessionLocal() as db:
        dining = db.scalars(select(Category).where(Category.owner_id == uid)).all()
        assert all(c.rollover_goal_id is None for c in dining)


def test_subscriptions_page(client):
    make_user("s@example.com")
    login(client, "s@example.com")
    t = csrf(client)
    today = dt.date.today().isoformat()
    client.post("/bills/new", data={"csrf_token": t, "name": "StreamCo", "amount": "15.99", "frequency": "monthly",
                "next_due": today, "subscription": "on", "active": "on"})
    client.post("/bills/new", data={"csrf_token": t, "name": "Cloud storage", "amount": "99", "frequency": "yearly",
                "next_due": today, "subscription": "on", "active": "on"})
    client.post("/bills/new", data={"csrf_token": t, "name": "Rent", "amount": "1200", "frequency": "monthly",
                "next_due": today, "active": "on"})
    page = client.get("/subscriptions").text
    assert "StreamCo" in page and "Cloud storage" in page and "Rent" not in page
    assert "$24.24" in page            # 15.99 + 99/12 a month
    assert "$290.88" in page           # a year
    assert "Renewing in the next week" in page
    assert 'href="/subscriptions"' in client.get("/bills").text


def test_debt_what_if(client):
    make_user("d@example.com")
    login(client, "d@example.com")
    t = csrf(client)
    client.post("/debts/new", data={"csrf_token": t, "name": "Card", "balance": "5000", "apr": "24",
                "min_payment": "150", "next_due": dt.date.today().isoformat(), "active": "on"})
    page = client.get("/debts").text
    assert "What if you paid more?" in page
    assert 'data-whatif' in page and 'data-extra="1000"' in page
    assert "months sooner" in page
