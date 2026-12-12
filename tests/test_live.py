import datetime as dt

from tests.conftest import csrf, login, make_user


def _version(owner_id):
    from app.db import SessionLocal
    from app.models import LedgerVersion

    with SessionLocal() as db:
        row = db.get(LedgerVersion, owner_id)
        return row.version if row else 0


def test_writes_bump_ledger_version(client):
    uid = make_user("v@example.com")
    login(client, "v@example.com")
    t = csrf(client)
    before = _version(uid)
    client.post("/bills/new", data={"csrf_token": t, "name": "Power", "amount": "80", "frequency": "monthly",
                "next_due": dt.date.today().isoformat(), "active": "on"})
    after_create = _version(uid)
    assert after_create > before
    other = make_user("o@example.com")
    assert _version(other) == 0  # another user's ledger is untouched


def test_event_stream_requires_session(client):
    r = client.get("/api/events")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "event: logout" in r.text


def test_dashboard_has_live_hooks(client):
    make_user("h@example.com")
    login(client, "h@example.com")
    page = client.get("/").text
    assert "data-live" in page and "data-live-region" in page
    assert "/static/app.js" in page and "<script>" not in page


def test_home_screen_manifest_is_public(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    data = r.json()
    assert data["display"] == "standalone" and data["start_url"] == "/"
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert client.get("/static/icons/apple-touch-icon.png").status_code == 200


def test_recap_email_renders_charts(client):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.emailer import render_recap
    from app.models import User

    uid = make_user("e@example.com")
    login(client, "e@example.com")
    t = csrf(client)
    today = dt.date.today()
    client.post("/paychecks/new", data={"csrf_token": t, "name": "Job", "amount": "2000", "frequency": "biweekly",
                "start_date": today.isoformat(), "active": "on"})
    client.post("/categories/new", data={"csrf_token": t, "name": "Food", "kind": "spending",
                "alloc_type": "fixed", "alloc_value": "300", "active": "on"})
    client.post("/bills/new", data={"csrf_token": t, "name": "Rent", "amount": "900", "frequency": "once",
                "next_due": today.isoformat(), "active": "on"})
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.id == uid))
        subject, text, html = render_recap(db, user, today)
    assert "$1,100.00 available to spend" in subject
    assert "Where your paycheck goes" in html and "Food" in html and "Rent" in html
    assert "<script" not in html.lower()
