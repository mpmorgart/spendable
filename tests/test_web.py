import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from tests.conftest import csrf, csrf_from, login, make_user

PW = "Correct-Horse-9-Battery"


def test_first_run_setup_requires_token(client, caplog):
    import logging

    from app.startup import init_db

    caplog.set_level(logging.WARNING)
    init_db(issue_setup_token=True)
    token = [r.getMessage() for r in caplog.records if "setup token" in r.getMessage()][-1].split()[-2]
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/login", follow_redirects=False).headers["location"] == "/setup"
    page = client.get("/setup")
    data = {"setup_token": "wrong", "display_name": "Admin", "email": "admin@example.com",
            "password": PW, "password2": PW, "csrf_token": csrf_from(page.text)}
    assert client.post("/setup", data=data).status_code == 400
    data["setup_token"] = token
    r = client.post("/setup", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/login"
    assert login(client, "admin@example.com").headers["location"] == "/"


def test_security_headers_and_cookie_flags(client):
    make_user("a@example.com")
    r = login(client, "a@example.com")
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    page = client.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"


def test_lockout_after_failed_logins(client):
    make_user("b@example.com")
    for _ in range(5):
        assert login(client, "b@example.com", "wrong-password").status_code == 400
    # Correct password is still refused while locked.
    assert login(client, "b@example.com").status_code == 400


def test_csrf_required(client):
    make_user("c@example.com")
    login(client, "c@example.com")
    r = client.post("/bills/new", data={"name": "X", "amount": "1", "frequency": "monthly", "next_due": "2026-01-01"})
    assert r.status_code == 400
    r = client.post("/bills/new", data={"name": "X", "amount": "1", "frequency": "monthly",
                                        "next_due": "2026-01-01", "csrf_token": "forged"})
    assert r.status_code == 400


def test_full_finance_flow(client):
    make_user("d@example.com")
    login(client, "d@example.com")
    t = csrf(client)
    today = dt.date.today()
    assert client.post("/paychecks/new", data={"csrf_token": t, "name": "Job", "amount": "2,000.00",
                       "frequency": "biweekly", "start_date": today.isoformat(), "active": "on"},
                       follow_redirects=False).status_code == 303
    client.post("/categories/new", data={"csrf_token": t, "name": "Food", "kind": "spending",
                "alloc_type": "fixed", "alloc_value": "300", "active": "on"})
    client.post("/bills/new", data={"csrf_token": t, "name": "Rent", "amount": "900", "frequency": "once",
                "next_due": today.isoformat(), "active": "on"})
    client.post("/debts/new", data={"csrf_token": t, "name": "Card", "balance": "1000", "apr": "19.9",
                "min_payment": "35", "next_due": today.isoformat(), "active": "on"})
    client.post("/transactions/new", data={"csrf_token": t, "amount": "25", "date": today.isoformat(),
                "description": "Lunch", "next": "/"})
    page = client.get("/")
    assert page.status_code == 200
    assert "$1,040.00" in page.text  # 2000 - 900 - 35 - 25
    assert client.get("/plan").status_code == 200
    assert "Avalanche" in client.get("/debts").text
    bad = client.post("/bills/new", data={"csrf_token": t, "name": "Bad", "amount": "abc",
                      "frequency": "monthly", "next_due": "2026-01-01"})
    assert bad.status_code == 400 and "must be a number" in bad.text


def test_users_cannot_touch_each_others_data(client):
    from app.db import SessionLocal
    from app.models import Bill, Category

    a = make_user("owner@example.com")
    make_user("intruder@example.com")
    with SessionLocal() as db:
        bill = Bill(owner_id=a, name="Secret", amount=Decimal(10), frequency="monthly",
                    next_due=dt.date(2026, 1, 1), autopay=False, active=True)
        cat = Category(owner_id=a, name="Mine", kind="spending", alloc_type="fixed", alloc_value=Decimal(1), active=True)
        db.add_all([bill, cat])
        db.commit()
        bill_id, cat_id = bill.id, cat.id
    login(client, "intruder@example.com")
    t = csrf(client)
    assert "Secret" not in client.get("/bills").text
    assert client.get(f"/bills/{bill_id}/edit").status_code == 404
    assert client.post(f"/bills/{bill_id}/delete", data={"csrf_token": t}).status_code == 404
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "5", "date": "2026-01-01",
                    "description": "x", "category_id": str(cat_id)})
    assert r.status_code == 400 and "Invalid category" in r.text


def test_sharing_view_only(client):
    make_user("sharer@example.com")
    viewer_id = make_user("viewer@example.com")
    login(client, "sharer@example.com")
    t = csrf(client)
    client.post("/bills/new", data={"csrf_token": t, "name": "Electric", "amount": "80",
                "frequency": "monthly", "next_due": "2026-01-05", "active": "on"})
    client.post("/account/shares", data={"csrf_token": t, "email": "viewer@example.com", "level": "view"})

    login(client, "viewer@example.com")
    t = csrf(client)
    assert "Electric" not in client.get("/bills").text
    from app.db import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        owner_id = db.scalar(select(User.id).where(User.id != viewer_id))
    client.post("/ledger/switch", data={"csrf_token": t, "owner_id": str(owner_id)})
    assert "Electric" in client.get("/bills").text
    assert client.get("/bills/new").status_code == 403


def test_rbac_and_escalation_guards(client):
    from app.db import SessionLocal
    from app.models import Role, User

    admin_id = make_user("root@example.com", role="Administrator")
    make_user("mgr@example.com", role="User Manager")
    member_id = make_user("member@example.com")

    login(client, "member@example.com")
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/roles").status_code == 403

    login(client, "mgr@example.com")
    t = csrf(client)
    assert client.get("/admin/users").status_code == 200
    assert client.get("/admin/roles").status_code == 403
    # Cannot reset an Administrator's password or disable them.
    assert client.post(f"/admin/users/{admin_id}/reset-password", data={"csrf_token": t}).status_code == 403
    assert client.post(f"/admin/users/{admin_id}/toggle", data={"csrf_token": t}).status_code == 403
    # Can reset a Member, who then must change password.
    r = client.post(f"/admin/users/{member_id}/reset-password", data={"csrf_token": t})
    assert r.status_code == 200 and "temporary password" in r.text
    with SessionLocal() as db:
        admin_role = db.scalar(select(Role).where(Role.name == "Administrator"))
        assert db.get(User, member_id).must_change_password
    # Cannot create a user with the Administrator role (no assign_role permission -> default role).
    client.post("/admin/users/new", data={"csrf_token": t, "display_name": "New", "email": "new@example.com",
                "role_id": str(admin_role.id)})
    with SessionLocal() as db:
        new = [u for u in db.scalars(select(User)) if u.email == "new@example.com"][0]
        assert new.role.name == "Member"

    login(client, "root@example.com")
    t = csrf(client)
    # Last admin cannot be disabled (self-management is blocked too).
    assert client.post(f"/admin/users/{admin_id}/toggle", data={"csrf_token": t}).status_code == 400
    # Custom role with selected permissions.
    r = client.post("/admin/roles/new", data={"csrf_token": t, "name": "Auditor",
                    "permissions": ["audit.read", "finance.read"]}, follow_redirects=False)
    assert r.status_code == 303
    assert "user.password_reset" in client.get("/admin/audit").text


def test_must_change_password_enforced(client):
    make_user("temp@example.com", must_change_password=True)
    login(client, "temp@example.com")
    assert client.get("/", follow_redirects=False).headers["location"] == "/account/password"
    t = csrf_from(client.get("/account/password").text)
    new = "Another-Strong-Pass-42"
    r = client.post("/account/password", data={"csrf_token": t, "current_password": PW,
                    "new_password": new, "new_password2": new}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/").status_code == 200


def test_totp_login(client):
    import pyotp

    from app.db import SessionLocal
    from app.models import User

    secret = pyotp.random_base32()
    uid = make_user("mfa@example.com", totp_secret=secret, totp_enabled=True)
    r = login(client, "mfa@example.com")
    assert r.headers["location"] == "/login/2fa"
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    t = csrf_from(client.get("/login/2fa").text)
    assert client.post("/login/2fa", data={"csrf_token": t, "code": "000000"}).status_code == 400
    code = pyotp.TOTP(secret).now()
    r = client.post("/login/2fa", data={"csrf_token": t, "code": code}, follow_redirects=False)
    assert r.headers["location"] == "/"
    assert client.get("/").status_code == 200
    # Same code cannot be replayed.
    login(client, "mfa@example.com")
    t = csrf_from(client.get("/login/2fa").text)
    assert client.post("/login/2fa", data={"csrf_token": t, "code": code}).status_code == 400
    with SessionLocal() as db:
        assert db.get(User, uid).totp_last_step is not None


def test_daily_email_scheduler(app_env, monkeypatch):
    from app import config, scheduler
    from app.db import SessionLocal
    from app.models import User

    monkeypatch.setenv("FT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("FT_SMTP_FROM", "budget@example.com")
    config.get_settings.cache_clear()
    sent = []
    monkeypatch.setattr("app.emailer.send_email", lambda to, subject, text, html=None: sent.append((to, subject, text, html)))
    uid = make_user("mail@example.com")
    with SessionLocal() as db:
        u = db.get(User, uid)
        u.daily_email, u.email_hour, u.timezone = True, 7, "America/New_York"
        db.commit()
    early = dt.datetime(2026, 3, 9, 10, 0, tzinfo=dt.UTC)  # 06:00 New York
    assert scheduler.run_once(early) == 0
    later = dt.datetime(2026, 3, 9, 12, 0, tzinfo=dt.UTC)  # 08:00 New York
    assert scheduler.run_once(later) == 1
    assert scheduler.run_once(later) == 0  # only once per day
    to, subject, text, html = sent[0]
    assert to == "mail@example.com" and "available to spend" in subject
    assert "AVAILABLE TO SPEND" in text and "<html" in html


def test_category_with_a_monthly_amount(client):
    make_user("m@example.com")
    login(client, "m@example.com")
    t = csrf(client)
    form = client.get("/categories/new").text
    assert 'value="monthly"' in form and "Per month" in form
    r = client.post("/categories/new", data={"csrf_token": t, "name": "Gas", "kind": "spending",
                    "alloc_type": "monthly", "alloc_value": "600", "active": "on"}, follow_redirects=False)
    assert r.status_code == 303
    assert "$600.00 a month" in client.get("/categories").text
