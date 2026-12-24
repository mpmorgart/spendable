"""Passwords, sessions, CSRF, rate limiting and request dependencies."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .crypto import keyring
from .db import get_db
from .models import AuditLog, LedgerShare, User, UserSession, utcnow
from .permissions import FINANCE_READ, FINANCE_WRITE

SESSION_COOKIE = "ft_session"

# Argon2id with OWASP-recommended parameters
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)

# Pre-computed hash used to equalize timing when an account doesn't exist.
_DUMMY_HASH = _ph.hash("not-a-real-password-" + secrets.token_hex(8))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(hash_: str | None, password: str) -> bool:
    try:
        return _ph.verify(hash_ or _DUMMY_HASH, password) and hash_ is not None
    except (VerificationError, InvalidHashError):
        return False


def password_needs_rehash(hash_: str) -> bool:
    return _ph.check_needs_rehash(hash_)


def password_problems(password: str, email: str = "") -> list[str]:
    s = get_settings()
    problems = []
    if len(password) < s.password_min_length:
        problems.append(f"Password must be at least {s.password_min_length} characters.")
    if len(password) > 256:
        problems.append("Password must be at most 256 characters.")
    classes = sum(
        [
            any(c.islower() for c in password),
            any(c.isupper() for c in password),
            any(c.isdigit() for c in password),
            any(not c.isalnum() for c in password),
        ]
    )
    if classes < 3:
        problems.append(
            "Password must use at least three of: lowercase, uppercase, digits, symbols."
        )
    if email and email.split("@")[0].lower() in password.lower() and len(email.split("@")[0]) > 2:
        problems.append("Password must not contain your email name.")
    return problems


# ---------------------------------------------------------------------------
# Client IP and audit
# ---------------------------------------------------------------------------
def client_ip(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def audit(
    db: Session,
    action: str,
    request: Request | None = None,
    actor: User | None = None,
    target_user_id: int | None = None,
    detail: str | None = None,
) -> None:
    db.add(
        AuditLog(
            action=action,
            actor_id=actor.id if actor else None,
            target_user_id=target_user_id,
            ip=client_ip(request) if request else None,
            detail=detail,
        )
    )


# ---------------------------------------------------------------------------
# In-memory rate limiter (per IP), complements per-account lockout in the DB
# ---------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """Record a hit; return False if the key is over the limit."""
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self.lock:
            self.hits.clear()


login_limiter = RateLimiter(limit=20, window_seconds=300)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_for(token: str) -> str:
    """CSRF token derived from the session token; never stored."""
    return keyring().blind_index(token, "csrf")


def mask_csrf(token: str) -> str:
    """A fresh-looking copy of a CSRF token for each page.

    Pages are compressed, so a token that is the same on every page could be guessed a
    character at a time from response sizes (the BREACH attack). XOR-ing it with a new
    random pad each time makes it look different on every page while staying checkable."""
    raw = token.encode()
    pad = secrets.token_bytes(len(raw))
    return pad.hex() + bytes(a ^ b for a, b in zip(raw, pad, strict=True)).hex()


def csrf_matches(expected: str, submitted: str) -> bool:
    """True if the submitted token (masked, or plain) is the expected one."""
    if not expected or not submitted:
        return False
    if len(submitted) == 4 * len(expected):
        try:
            data = bytes.fromhex(submitted)
        except ValueError:
            return False
        half = len(data) // 2
        submitted = bytes(a ^ b for a, b in zip(data[half:], data[:half], strict=True)).decode("latin-1")
    return hmac.compare_digest(expected.encode(), submitted.encode("latin-1", "replace"))


def create_session(db: Session, user: User, request: Request, pending_2fa: bool) -> str:
    s = get_settings()
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.add(
        UserSession(
            token_hash=_hash_token(token),
            user_id=user.id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + dt.timedelta(hours=s.session_absolute_hours),
            pending_2fa=pending_2fa,
            ip=client_ip(request),
            user_agent=(request.headers.get("user-agent") or "")[:300],
        )
    )
    return token


def set_session_cookie(response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=s.secure_cookies,
        samesite="strict",
        max_age=s.session_absolute_hours * 3600,
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def end_user_sessions(db: Session, user_id: int, except_hash: str | None = None) -> None:
    q = db.query(UserSession).filter(UserSession.user_id == user_id)
    if except_hash:
        q = q.filter(UserSession.token_hash != except_hash)
    q.delete(synchronize_session=False)


@dataclass
class Auth:
    user: User
    session: UserSession
    token: str

    @property
    def csrf(self) -> str:
        return csrf_for(self.token)


class LoginRequired(Exception):
    """Raised to redirect the browser to the login page."""


class PasswordChangeRequired(Exception):
    pass


class TwoFactorSetupRequired(Exception):
    pass


def load_session(
    db: Session, request: Request, allow_pending_2fa: bool = False, touch: bool = True
) -> Auth | None:
    """Return the signed-in session, or None.

    touch=False is for background requests (the live-update stream): they must
    not keep an idle session alive.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == _hash_token(token)))
    if sess is None:
        return None
    now = utcnow()
    idle = dt.timedelta(minutes=get_settings().session_idle_minutes)
    if sess.expires_at < now or sess.last_seen_at + idle < now:
        db.delete(sess)
        db.commit()
        return None
    if sess.pending_2fa and not allow_pending_2fa:
        return None
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        db.delete(sess)
        db.commit()
        return None
    if touch and (now - sess.last_seen_at).total_seconds() > 30:
        sess.last_seen_at = now
        db.commit()
    return Auth(user=user, session=sess, token=token)


def current_auth(request: Request, db: Session = Depends(get_db)) -> Auth:
    auth = load_session(db, request)
    if auth is None:
        raise LoginRequired()
    if auth.user.must_change_password and request.url.path not in (
        "/account/password",
        "/logout",
    ):
        raise PasswordChangeRequired()
    if (
        get_settings().require_2fa_for_all
        and not auth.user.totp_enabled
        and not request.url.path.startswith("/account")
        and request.url.path != "/logout"
    ):
        raise TwoFactorSetupRequired()
    request.state.auth = auth
    return auth


def require(*perms: str):
    """Dependency factory: the current user must hold every listed permission."""

    def dep(auth: Auth = Depends(current_auth)) -> Auth:
        missing = [p for p in perms if not auth.user.can(p)]
        if missing:
            raise HTTPException(status_code=403, detail="You do not have permission to do that.")
        return auth

    return dep


async def csrf_protect(request: Request, csrf_token: str = Form("")) -> None:
    """Validate the CSRF token on state-changing requests."""
    token = request.cookies.get(SESSION_COOKIE, "")
    expected = csrf_for(token) if token else ""
    if not token or not csrf_matches(expected, csrf_token):
        raise HTTPException(status_code=400, detail="Invalid or missing CSRF token. Reload the page and try again.")


# ---------------------------------------------------------------------------
# Ledger context: whose finances are being viewed, and with what access
# ---------------------------------------------------------------------------
@dataclass
class Ledger:
    auth: Auth
    owner: User
    can_write: bool

    @property
    def owner_id(self) -> int:
        return self.owner.id

    @property
    def is_own(self) -> bool:
        return self.owner.id == self.auth.user.id


def resolve_ledger(db: Session, auth: Auth) -> Ledger:
    user = auth.user
    target = auth.session.active_ledger_id
    if target and target != user.id:
        share = db.scalar(
            select(LedgerShare).where(
                LedgerShare.owner_id == target, LedgerShare.grantee_id == user.id
            )
        )
        owner = db.get(User, target) if share else None
        if share and owner and owner.is_active and user.can(FINANCE_READ):
            return Ledger(auth, owner, share.level == "edit" and user.can(FINANCE_WRITE))
        auth.session.active_ledger_id = None
        db.commit()
    return Ledger(auth, user, user.can(FINANCE_WRITE))


def ledger_read(db: Session = Depends(get_db), auth: Auth = Depends(require(FINANCE_READ))) -> Ledger:
    return resolve_ledger(db, auth)


def ledger_write(db: Session = Depends(get_db), auth: Auth = Depends(require(FINANCE_READ))) -> Ledger:
    ledger = resolve_ledger(db, auth)
    if not ledger.can_write:
        raise HTTPException(status_code=403, detail="You have read-only access to this ledger.")
    return ledger
