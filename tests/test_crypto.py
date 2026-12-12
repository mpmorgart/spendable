import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.crypto import CryptoError, KeyRing, generate_key


def test_roundtrip_and_context_binding():
    kr = KeyRing(generate_key())
    ct = kr.encrypt("hello", "bills.name")
    assert ct.startswith("v1:") and "hello" not in ct
    assert kr.decrypt(ct, "bills.name") == "hello"
    with pytest.raises(CryptoError):
        kr.decrypt(ct, "bills.notes")  # moved to another column


def test_tamper_detected():
    kr = KeyRing(generate_key())
    ct = kr.encrypt("1234.56", "debts.balance")
    head, payload = ct.rsplit(":", 1)
    bad = payload[:-4] + ("AAAA" if payload[-4:] != "AAAA" else "BBBB")
    with pytest.raises(CryptoError):
        kr.decrypt(f"{head}:{bad}", "debts.balance")


def test_nonce_is_random():
    kr = KeyRing(generate_key())
    assert kr.encrypt("x", "c") != kr.encrypt("x", "c")


def test_wrong_key_fails_and_rotation_keyring():
    old, new = generate_key(), generate_key()
    ct = KeyRing(old).encrypt("secret", "c")
    with pytest.raises(CryptoError):
        KeyRing(new).decrypt(ct, "c")
    ring = KeyRing(new, [old])
    assert ring.decrypt(ct, "c") == "secret"
    assert ring.needs_rotation(ct)


def test_invalid_key_rejected():
    with pytest.raises(CryptoError):
        KeyRing("")
    with pytest.raises(CryptoError):
        KeyRing("dG9vc2hvcnQ=")


def test_values_are_encrypted_at_rest(app_env):
    from app.db import SessionLocal
    from app.models import Bill
    from tests.conftest import make_user

    uid = make_user("alice@example.com")
    with SessionLocal() as db:
        db.add(Bill(owner_id=uid, name="Rent Payment", amount=Decimal("1850.00"), frequency="monthly",
                    next_due=dt.date(2026, 1, 1), autopay=True, active=True, category="Housing"))
        db.commit()
        raw = db.execute(text("SELECT * FROM bills")).mappings().one()
        dump = " ".join(str(v) for v in raw.values())
        for plain in ("Rent Payment", "1850", "monthly", "2026-01-01", "Housing"):
            assert plain not in dump
        user_raw = " ".join(str(v) for v in db.execute(text("SELECT * FROM users")).mappings().one().values())
        assert "alice@example.com" not in user_raw
        assert db.get(Bill, raw["id"]).name == "Rent Payment"


def test_key_rotation_command(app_env, monkeypatch):
    from app import config, crypto
    from app.cli import rotate_key
    from app.db import SessionLocal
    from app.models import User
    from tests.conftest import make_user

    uid = make_user("rot@example.com")
    old = config.get_settings().encryption_key
    new = generate_key()
    monkeypatch.setenv("FT_ENCRYPTION_KEY", new)
    monkeypatch.setenv("FT_OLD_ENCRYPTION_KEYS", old)
    config.get_settings.cache_clear()
    crypto.reset_keyring()
    rotate_key()

    monkeypatch.setenv("FT_OLD_ENCRYPTION_KEYS", "")
    config.get_settings.cache_clear()
    crypto.reset_keyring()
    with SessionLocal() as db:
        u = db.get(User, uid)
        assert u.email == "rot@example.com"
        assert u.email_bidx == crypto.email_index("rot@example.com")
    monkeypatch.setenv("FT_ENCRYPTION_KEY", old)
    config.get_settings.cache_clear()
    crypto.reset_keyring()
