"""Web Push (RFC 8030) with VAPID (RFC 8292) and aes128gcm payload encryption (RFC 8291).

The server's VAPID key pair is generated on first use and stored encrypted in
app_settings. Push endpoints are only accepted on the browser vendors' push
services, so a subscription can't be used to make this server send requests
to arbitrary (for example internal) addresses.
"""
from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import http_ece
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from sqlalchemy.orm import Session

from .config import get_settings
from .models import AppSetting, PushSubscription

log = logging.getLogger("finance_tracker.push")

VAPID_KEY = "vapid_private_key"
# Push services of Chrome/Edge/Android, Firefox, Safari (macOS and iOS) and Windows.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com",
              "push.services.mozilla.com", "web.push.apple.com", "notify.windows.com")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def valid_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and parts.port in (None, 443) and len(url) <= 1000
            and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS))


def _private_key(db: Session) -> ec.EllipticCurvePrivateKey:
    row = db.get(AppSetting, VAPID_KEY)
    if row is None:
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        db.add(AppSetting(key=VAPID_KEY, value=pem))
        db.commit()
        return key
    return serialization.load_pem_private_key(row.value.encode(), password=None)


def public_key(db: Session) -> str:
    """Application server key for PushManager.subscribe (uncompressed P-256 point, base64url)."""
    pub = _private_key(db).public_key().public_bytes(serialization.Encoding.X962,
                                                      serialization.PublicFormat.UncompressedPoint)
    return _b64(pub)


def _vapid_header(key: ec.EllipticCurvePrivateKey, endpoint: str) -> str:
    parts = urlsplit(endpoint)
    s = get_settings()
    sub = f"mailto:{s.smtp_from}" if s.smtp_from else s.base_url
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": sub}
    signing_input = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode()) + "." + _b64(json.dumps(claims).encode())
    r, s_ = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    jwt = signing_input + "." + _b64(r.to_bytes(32, "big") + s_.to_bytes(32, "big"))
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return f"vapid t={jwt}, k={_b64(pub)}"


def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    return http_ece.encrypt(payload, private_key=ec.generate_private_key(ec.SECP256R1()), dh=_unb64(p256dh),
                            auth_secret=_unb64(auth), version="aes128gcm")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never follow a push service elsewhere
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _post(url: str, body: bytes, headers: dict) -> int:
    if not valid_endpoint(url):
        raise ValueError("push endpoint not allowed")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310 - checked above
    try:
        with _opener.open(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def send(db: Session, sub: PushSubscription, title: str, body: str, url: str = "/", tag: str = "") -> bool:
    """Deliver one notification. Subscriptions the push service says are gone are deleted."""
    if not valid_endpoint(sub.endpoint):
        db.delete(sub)
        return False
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag}).encode()
    key = _private_key(db)
    headers = {"Authorization": _vapid_header(key, sub.endpoint), "Content-Encoding": "aes128gcm",
               "Content-Type": "application/octet-stream", "TTL": str(12 * 3600), "Urgency": "normal"}
    try:
        status = _post(sub.endpoint, encrypt(payload, sub.p256dh, sub.auth), headers)
    except Exception:  # noqa: BLE001
        log.exception("Push delivery failed for subscription id=%s", sub.id)
        return False
    if status in (404, 410):
        log.info("Push subscription id=%s expired; removing", sub.id)
        db.delete(sub)
        return False
    if status >= 300:
        log.warning("Push service returned %s for subscription id=%s", status, sub.id)
        return False
    return True
