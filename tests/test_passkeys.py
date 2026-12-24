"""Passkeys (Face ID): adding one, signing in with it, and the ways that must fail."""
import base64
import hashlib
import json
import os
import re

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select

from tests.conftest import csrf, csrf_from, login, make_user

ORIGIN = "http://localhost:8000"
RP_ID = "localhost"
PASSWORD = "Correct-Horse-9-Battery"


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Device:
    """A software authenticator: what an iPhone does after Face ID succeeds."""

    def __init__(self, uv: bool = True):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.counter = 0
        self.user_handle = None
        self.flags = 0x01 | (0x04 if uv else 0)   # user present, user verified

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def create(self, options: dict, origin: str = ORIGIN) -> str:
        self.user_handle = unb64u(options["user"]["id"])
        cdj = json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": origin,
                          "crossOrigin": False}).encode()
        auth = (hashlib.sha256(options["rp"]["id"].encode()).digest() + bytes([self.flags | 0x40])
                + self.counter.to_bytes(4, "big") + bytes(16) + len(self.cred_id).to_bytes(2, "big")
                + self.cred_id + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return json.dumps({"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                           "clientExtensionResults": {},
                           "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(att),
                                        "transports": ["internal", "hybrid"]}})

    def get(self, options: dict, origin: str = ORIGIN, counter_step: int = 1) -> str:
        self.counter += counter_step
        cdj = json.dumps({"type": "webauthn.get", "challenge": options["challenge"], "origin": origin,
                          "crossOrigin": False}).encode()
        auth = hashlib.sha256(RP_ID.encode()).digest() + bytes([self.flags]) + self.counter.to_bytes(4, "big")
        sig = self.key.sign(auth + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return json.dumps({"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                           "clientExtensionResults": {},
                           "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(auth),
                                        "signature": b64u(sig), "userHandle": b64u(self.user_handle)}})


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    from app import config
    monkeypatch.setenv("FT_BASE_URL", ORIGIN)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def add_passkey(client, device: Device, name="iPhone") -> dict:
    token = csrf(client, "/account")
    r = client.post("/account/passkeys/options", data={"csrf_token": token, "password": PASSWORD})
    assert r.status_code == 200, r.text
    opts = r.json()
    assert opts["rp"]["id"] == RP_ID
    assert opts["authenticatorSelection"]["userVerification"] == "required"
    r = client.post("/account/passkeys", data={"csrf_token": token, "name": name, "credential": device.create(opts)})
    return r


def passkey_signin(client, device: Device, **kw):
    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    opts = client.post("/login/passkey/options", data={"csrf_token": token}).json()
    return client.post("/login/passkey", data={"csrf_token": token, "credential": device.get(opts, **kw)})


def _audit(action):
    from app.db import SessionLocal
    from app.models import AuditLog
    with SessionLocal() as db:
        return [a for a in db.scalars(select(AuditLog)) if a.action == action]


def test_add_and_sign_in_skips_password_and_2fa(client):
    from app.db import SessionLocal
    from app.models import Passkey, User
    make_user("me@example.com")
    with SessionLocal() as db:       # 2FA is on: a passkey still signs in by itself
        u = db.scalar(select(User))
        u.totp_enabled, u.totp_secret = True, "JBSWY3DPEHPK3PXP"
        db.commit()
    import pyotp
    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    client.post("/login", data={"email": "me@example.com", "password": PASSWORD, "csrf_token": token})
    client.post("/login/2fa", data={"csrf_token": csrf(client, "/login/2fa"),
                                    "code": pyotp.TOTP("JBSWY3DPEHPK3PXP").now()})

    phone = Device()
    r = add_passkey(client, phone)
    assert r.status_code == 200 and r.json()["redirect"] == "/account"
    page = client.get("/account").text
    assert "iPhone" in page and "Not used yet" in page
    with SessionLocal() as db:
        pk = db.scalar(select(Passkey))
        assert pk.name == "iPhone" and pk.transports == "internal,hybrid" and pk.credential_id == phone.cred_id

    r = passkey_signin(client, phone)
    assert r.status_code == 200 and r.json() == {"redirect": "/"}
    assert client.get("/", follow_redirects=False).status_code == 200      # fully signed in, no 2FA step
    assert "Last used" in client.get("/account").text
    assert _audit("account.passkey_added") and any("passkey" in (a.detail or "") for a in _audit("login.success"))


def test_adding_needs_password_and_user_verification(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/account")
    r = client.post("/account/passkeys/options", data={"csrf_token": token, "password": "wrong"})
    assert r.status_code == 400 and "incorrect" in r.json()["error"]
    # Without CSRF token: refused.
    assert client.post("/account/passkeys/options", data={"password": PASSWORD}).status_code in (400, 422)
    # A device that didn't verify the user (no Face ID) is refused.
    r = add_passkey(client, Device(uv=False))
    assert r.status_code == 400
    # Wrong origin (a look-alike site) is refused.
    opts = client.post("/account/passkeys/options", data={"csrf_token": token, "password": PASSWORD}).json()
    r = client.post("/account/passkeys", data={"csrf_token": token, "name": "x",
                                               "credential": Device().create(opts, origin="https://evil.example")})
    assert r.status_code == 400


def test_challenges_are_single_use_and_bound(client):
    make_user("me@example.com")
    make_user("other@example.com")
    login(client, "me@example.com")
    phone = Device()
    assert add_passkey(client, phone).status_code == 200

    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    opts = client.post("/login/passkey/options", data={"csrf_token": token}).json()
    signed = phone.get(opts)
    assert client.post("/login/passkey", data={"csrf_token": token, "credential": signed}).status_code == 200
    # The same signed response again (a replay): refused.
    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    r = client.post("/login/passkey", data={"csrf_token": token, "credential": signed})
    assert r.status_code == 400 and "expired" in r.json()["error"]

    # A registration challenge issued to another user can't be used to add a passkey here.
    login(client, "other@example.com")
    other_opts = client.post("/account/passkeys/options",
                             data={"csrf_token": csrf(client, "/account"), "password": PASSWORD}).json()
    login(client, "me@example.com")
    r = client.post("/account/passkeys", data={"csrf_token": csrf(client, "/account"), "name": "x",
                                               "credential": Device().create(other_opts)})
    assert r.status_code == 400
    # A login challenge can't be used for registration.
    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    login_opts = client.post("/login/passkey/options", data={"csrf_token": token}).json()
    login(client, "me@example.com")
    fake = {"challenge": login_opts["challenge"], "rp": {"id": RP_ID}, "user": {"id": b64u(b"x" * 32)}}
    r = client.post("/account/passkeys", data={"csrf_token": csrf(client, "/account"), "name": "x",
                                               "credential": Device().create(fake)})
    assert r.status_code == 400


def test_unknown_disabled_and_locked(client):
    import datetime as dt

    from app.db import SessionLocal
    from app.models import User, utcnow
    make_user("me@example.com")
    login(client, "me@example.com")
    phone = Device()
    add_passkey(client, phone)

    stranger = Device()
    stranger.user_handle = b"z" * 32
    r = passkey_signin(client, stranger)
    assert r.status_code == 400 and "isn't set up here" in r.json()["error"]

    with SessionLocal() as db:
        u = db.scalar(select(User))
        u.locked_until = utcnow() + dt.timedelta(minutes=10)
        db.commit()
    assert passkey_signin(client, phone).status_code == 400
    with SessionLocal() as db:
        u = db.scalar(select(User))
        u.locked_until, u.is_active = None, False
        db.commit()
    r = passkey_signin(client, phone)
    assert r.status_code == 400 and client.get("/", follow_redirects=False).status_code == 303


def test_remove_own_and_admin_reset(client):
    from app.db import SessionLocal
    from app.models import Passkey
    make_user("admin@example.com", role="Administrator")
    uid = make_user("me@example.com")
    make_user("other@example.com")
    login(client, "me@example.com")
    phone, ipad = Device(), Device()
    add_passkey(client, phone, "iPhone")
    add_passkey(client, ipad, "iPad")
    with SessionLocal() as db:
        ids = [p.id for p in db.scalars(select(Passkey))]

    login(client, "other@example.com")          # someone else can't remove it
    r = client.post(f"/account/passkeys/{ids[0]}/delete", data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert r.status_code == 404

    login(client, "me@example.com")
    client.post(f"/account/passkeys/{ids[0]}/delete", data={"csrf_token": csrf(client)})
    assert passkey_signin(client, phone).status_code == 400   # removed: no longer works
    assert passkey_signin(client, ipad).status_code == 200

    login(client, "admin@example.com")
    page = client.get(f"/admin/users/{uid}").text
    assert "Remove passkeys (1: iPad)" in page
    token = csrf_from(page)
    client.post(f"/admin/users/{uid}/reset-passkeys", data={"csrf_token": token})
    with SessionLocal() as db:
        assert db.scalar(select(Passkey)) is None
    assert _audit("user.passkeys_reset")


def test_login_page_and_account_page(client):
    make_user("me@example.com")
    html = client.get("/login").text
    assert 'id="passkey-signin"' in html and 'autocomplete="username webauthn"' in html
    assert "/static/passkey.js" in html and "<script>" not in html
    login(client, "me@example.com")
    acct = client.get("/account").text
    assert 'id="passkey-add"' in acct and re.search(r"Face ID and passkeys", acct)
    assert 'id="install-hint"' in client.get("/").text
