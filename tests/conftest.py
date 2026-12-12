import os
import re

import pytest

from app.crypto import generate_key

os.environ["FT_ENCRYPTION_KEY"] = generate_key()
os.environ["FT_SECURE_COOKIES"] = "false"


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FT_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    from app import config, crypto, db
    from app.security import login_limiter

    config.get_settings.cache_clear()
    crypto.reset_keyring()
    db.reset_engine()
    login_limiter.reset()
    from app.startup import init_db

    init_db()
    yield
    db.reset_engine()
    config.get_settings.cache_clear()


@pytest.fixture()
def client(app_env):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://testserver") as c:
        yield c


def make_user(email, role="Member", password="Correct-Horse-9-Battery", **kw):
    from sqlalchemy import select

    from app.crypto import email_index
    from app.db import SessionLocal
    from app.models import Role, User
    from app.security import hash_password

    with SessionLocal() as db:
        r = db.scalar(select(Role).where(Role.name == role))
        u = User(email=email, email_bidx=email_index(email), display_name=email.split("@")[0],
                 password_hash=hash_password(password), role_id=r.id, is_active=True,
                 timezone="UTC", daily_email=False, email_hour=7, **kw)
        db.add(u)
        db.commit()
        return u.id


def csrf_from(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "no csrf token in page"
    return m.group(1)


def login(client, email, password="Correct-Horse-9-Battery"):
    client.cookies.clear()
    page = client.get("/login")
    r = client.post("/login", data={"email": email, "password": password, "csrf_token": csrf_from(page.text)},
                    follow_redirects=False)
    return r


def csrf(client, path="/account"):
    return csrf_from(client.get(path).text)
