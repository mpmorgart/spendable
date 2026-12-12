"""Web Push subscriptions, delivery, alert dedupe, service worker and offline page."""
import base64
import datetime as dt
import json
from decimal import Decimal

import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import func, select

from app import push
from tests.conftest import csrf, login, make_user

FCM = "https://fcm.googleapis.com/fcm/send/abc123"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _browser_keys():
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return key, _b64(pub), _b64(b"0123456789abcdef")


def test_valid_endpoint_blocks_other_hosts():
    assert push.valid_endpoint(FCM)
    assert push.valid_endpoint("https://web.push.apple.com/QK123")
    assert push.valid_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    for bad in ("http://fcm.googleapis.com/x", "https://fcm.googleapis.com.evil.com/x",
                "https://127.0.0.1/x", "https://localhost/x", "https://fcm.googleapis.com:8443/x",
                "https://evilfcm.googleapis.com.attacker.net/", "file:///etc/passwd", ""):
        assert not push.valid_endpoint(bad), bad


def test_encrypt_round_trip_and_vapid_header(app_env):
    from app.db import SessionLocal

    key, p256dh, auth = _browser_keys()
    body = push.encrypt(b'{"title":"hi"}', p256dh, auth)
    assert http_ece.decrypt(body, private_key=key, auth_secret=base64.urlsafe_b64decode(auth + "=="),
                            version="aes128gcm") == b'{"title":"hi"}'
    with SessionLocal() as db:
        header = push._vapid_header(push._private_key(db), FCM)
        assert push.public_key(db) == push.public_key(db)  # generated once, then reused
    assert header.startswith("vapid t=") and ", k=" in header
    jwt = header.split("t=")[1].split(",")[0]
    claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert claims["exp"] > dt.datetime.now().timestamp()


def _subscribe(client, endpoint=FCM):
    _, p256dh, auth = _browser_keys()
    return client.post("/push/subscribe", data={"endpoint": endpoint, "p256dh": p256dh, "auth_key": auth,
                                                "csrf_token": csrf(client)})


def _subs(uid=None):
    from app.db import SessionLocal
    from app.models import PushSubscription

    with SessionLocal() as db:
        q = select(PushSubscription)
        if uid is not None:
            q = q.where(PushSubscription.user_id == uid)
        return list(db.scalars(q))


def test_subscribe_unsubscribe_and_ownership(client):
    a = make_user("a@example.com")
    b = make_user("b@example.com")
    login(client, "a@example.com")
    assert client.get("/push/key").json()["key"]
    assert _subscribe(client, "https://10.0.0.5/steal").status_code == 400
    assert _subscribe(client).status_code == 200
    assert _subscribe(client).status_code == 200  # same device again: no duplicate
    [sub] = _subs(a)
    assert "Notifications" in client.get("/account").text

    login(client, "b@example.com")
    assert client.post(f"/push/{sub.id}/delete", data={"csrf_token": csrf(client)}).status_code == 404
    client.post("/push/unsubscribe", data={"endpoint": FCM, "csrf_token": csrf(client)})
    assert len(_subs(a)) == 1  # b can't remove a's device
    _subscribe(client)        # the browser now belongs to b
    assert _subs(a) == [] and len(_subs(b)) == 1

    # Endpoints are stored encrypted.
    from app.db import engine
    with engine().connect() as conn:
        raw = conn.exec_driver_sql("select endpoint from push_subscriptions").scalar()
    assert "fcm.googleapis.com" not in raw


def test_logout_removes_device_and_clears_site_data(client):
    uid = make_user("c@example.com")
    login(client, "c@example.com")
    _subscribe(client)
    r = client.post("/logout", data={"csrf_token": csrf(client), "push_endpoint": FCM}, follow_redirects=False)
    assert "cache" in r.headers.get("clear-site-data", "")
    assert _subs(uid) == []


def test_push_test_button(client, monkeypatch):
    sent = []
    monkeypatch.setattr(push, "_post", lambda url, body, headers: sent.append(url) or 201)
    make_user("d@example.com")
    login(client, "d@example.com")
    r = client.post("/push/test", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert "Turn on notifications" in r.text
    _subscribe(client)
    r = client.post("/push/test", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert "Test notification sent to 1 device" in r.text and sent == [FCM]


def test_scheduler_pushes_each_alert_once(client, monkeypatch):
    from app import scheduler
    from app.db import SessionLocal
    from app.models import Category, Paycheck, SentAlert, Transaction

    sent = []
    monkeypatch.setattr(push, "_post", lambda url, body, headers: sent.append(url) or 201)
    uid = make_user("e@example.com")
    login(client, "e@example.com")
    _subscribe(client)
    today = dt.date.today()
    with SessionLocal() as db:
        cat = Category(owner_id=uid, name="Food", kind="spending", alloc_type="fixed", alloc_value=Decimal("50"),
                       active=True)
        db.add(cat)
        db.add(Paycheck(owner_id=uid, name="Job", amount=Decimal("1000"), frequency="biweekly",
                        start_date=today - dt.timedelta(days=3), active=True))
        db.flush()
        db.add(Transaction(owner_id=uid, category_id=cat.id, date=today, amount=Decimal("90"), description="x"))
        db.commit()
    noon = dt.datetime.combine(today, dt.time(12), tzinfo=dt.UTC)
    first = scheduler.push_alerts(noon)
    assert first >= 1 and len(sent) == first
    assert scheduler.push_alerts(noon + dt.timedelta(minutes=15)) == 0  # already sent
    night = dt.datetime.combine(today, dt.time(23), tzinfo=dt.UTC)
    with SessionLocal() as db:
        db.query(SentAlert).delete()
        db.commit()
    assert scheduler.push_alerts(night) == 0  # quiet hours

    # Turning notifications off stops them; a gone subscription (410) is removed.
    monkeypatch.setattr(push, "_post", lambda url, body, headers: 410)
    scheduler.push_alerts(noon)
    assert _subs(uid) == []
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(SentAlert)) >= 1


def test_service_worker_and_offline_page(client):
    r = client.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache" and r.headers["service-worker-allowed"] == "/"
    r = client.get("/offline")
    assert r.status_code == 200 and "offline" in r.text.lower()
