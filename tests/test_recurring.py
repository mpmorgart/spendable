"""Recurring business entries post once per due date, respect end dates, skips and pauses."""
import datetime as dt
import re
from decimal import Decimal

from sqlalchemy import select

from app import recurring as rc
from tests.conftest import csrf, csrf_from, login, make_user
from tests.test_business import _create

D = dt.date


def _setup():
    from app.db import SessionLocal
    from app.models import Business, User
    db = SessionLocal()
    u = db.scalar(select(User))
    b = Business(owner_id=u.id, name="Shop", color="#047864", active=True, logo_version=0)
    db.add(b)
    db.commit()
    return db, b


def _rec(db, b, **kw):
    from app.models import BusinessRecurring
    v = {"kind": "expense", "description": "Studio rent", "amount": Decimal("1200"), "tax_line": "rent_property",
         "frequency": "monthly", "start_date": D(2026, 1, 1), "active": True, **kw}
    r = BusinessRecurring(business_id=b.id, **v)
    db.add(r)
    db.commit()
    return r


def _entries(db, b):
    from app.models import BusinessEntry
    return sorted(db.scalars(select(BusinessEntry).where(BusinessEntry.business_id == b.id)), key=lambda e: e.date)


def test_backfill_posts_once(client):
    make_user("me@example.com")
    db, b = _setup()
    r = _rec(db, b)
    assert rc.post_due(db, b.id, D(2026, 3, 15)) == 3
    db.commit()
    assert rc.post_due(db, b.id, D(2026, 3, 15)) == 0
    assert rc.post_due(db, b.id, D(2026, 3, 31)) == 0
    db.commit()
    got = _entries(db, b)
    assert [e.date for e in got] == [D(2026, 1, 1), D(2026, 2, 1), D(2026, 3, 1)]
    assert all(e.recurring_id == r.id and e.tax_line == "rent_property" for e in got)
    assert rc.post_due(db, b.id, D(2026, 4, 1)) == 1


def test_end_date_skip_pause_and_pending_income(client):
    make_user("me@example.com")
    db, b = _setup()
    _rec(db, b, end_date=D(2026, 2, 15))
    inc = _rec(db, b, kind="income", description="Retainer", party="Acme", tax_line=None, status="pending",
               frequency="weekly", start_date=D(2026, 3, 2), skip_dates="2026-03-09")
    paused = _rec(db, b, description="Software", active=False)
    rc.post_due(db, b.id, D(2026, 3, 20))
    db.commit()
    got = _entries(db, b)
    rent = [e for e in got if e.description == "Studio rent"]
    assert [e.date for e in rent] == [D(2026, 1, 1), D(2026, 2, 1)]
    ret = [e for e in got if e.description == "Retainer"]
    assert [e.date for e in ret] == [D(2026, 3, 2), D(2026, 3, 16)]
    assert all(e.status == "pending" and e.pending and e.party == "Acme" for e in ret)
    assert not [e for e in got if e.description == "Software"]
    soon = rc.upcoming([inc, paused], D(2026, 3, 20), days=14)
    assert [d for d, _ in soon] == [D(2026, 3, 23), D(2026, 3, 30)]


def test_recurring_pages(client):
    from app.db import SessionLocal
    from app.models import BusinessEntry, BusinessRecurring
    make_user("owner@example.com")
    make_user("viewer@example.com")
    login(client, "owner@example.com")
    bid = _create(client)
    today = dt.date.today()
    start = (today - dt.timedelta(days=65)).isoformat()
    page = client.get(f"/business/{bid}/recurring/new?kind=expense")
    assert page.status_code == 200
    data = {"csrf_token": csrf_from(page.text), "kind": "expense", "description": "Adobe", "amount": "59.99",
            "tax_line": "office", "frequency": "monthly", "start_date": start, "end_date": "", "party": "Adobe"}
    bad = client.post(f"/business/{bid}/recurring/new", data={**data, "tax_line": ""})
    assert bad.status_code == 400
    r = client.post(f"/business/{bid}/recurring/new", data=data, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        posted = [e for e in db.scalars(select(BusinessEntry)) if e.recurring_id]
        assert len(posted) in (2, 3)
        rid = db.scalar(select(BusinessRecurring)).id
    listing = client.get(f"/business/{bid}/recurring").text
    assert "Adobe" in listing and "Monthly" in listing
    assert "Coming up" in client.get(f"/business/{bid}").text
    assert "Auto" in client.get(f"/business/{bid}/expenses").text

    token = csrf(client, f"/business/{bid}/recurring")
    nxt = re.search(r'name="date" value="([\d-]+)"', listing).group(1)
    client.post(f"/business/{bid}/recurring/{rid}/skip", data={"csrf_token": token, "date": nxt})
    client.post(f"/business/{bid}/recurring/{rid}/pause", data={"csrf_token": token})
    with SessionLocal() as db:
        r = db.get(BusinessRecurring, rid)
        assert dt.date.fromisoformat(nxt) in r.skipped and not r.active

    s = client.get(f"/business/{bid}/settings").text
    client.post(f"/business/{bid}/shares", data={"csrf_token": csrf_from(s), "email": "viewer@example.com",
                                                 "level": "view"})
    login(client, "viewer@example.com")
    assert client.get(f"/business/{bid}/recurring").status_code == 200
    assert client.get(f"/business/{bid}/recurring/new").status_code == 403
    token = csrf(client)
    r = client.post(f"/business/{bid}/recurring/{rid}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 403

    login(client, "owner@example.com")
    token = csrf(client)
    client.post(f"/business/{bid}/recurring/{rid}/delete", data={"csrf_token": token})
    with SessionLocal() as db:
        assert db.scalar(select(BusinessRecurring)) is None
        assert [e for e in db.scalars(select(BusinessEntry)) if e.recurring_id]    # posted entries stay


def test_scheduler_housekeeping(client):
    from app.models import BusinessEntry, ImportDraft, User, utcnow
    from app.scheduler import housekeeping
    make_user("me@example.com")
    db, b = _setup()
    _rec(db, b, start_date=dt.date.today() - dt.timedelta(days=40))
    uid = db.scalar(select(User)).id
    db.add(ImportDraft(user_id=uid, target="income", ledger_id=uid, filename="old.csv", data=b"x",
                       created_at=utcnow() - dt.timedelta(hours=30)))
    db.add(ImportDraft(user_id=uid, target="income", ledger_id=uid, filename="new.csv", data=b"x"))
    db.commit()
    db.close()
    assert housekeeping() >= 1
    assert housekeeping() == 0
    from app.db import SessionLocal
    with SessionLocal() as db:
        assert [d.filename for d in db.scalars(select(ImportDraft))] == ["new.csv"]
        assert db.scalars(select(BusinessEntry)).first() is not None
