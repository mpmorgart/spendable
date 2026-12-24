from __future__ import annotations

import datetime as dt
import time

import pyotp
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import passkeys
from ..config import get_settings
from ..crypto import email_index
from ..db import get_db
from ..models import PushSubscription, Role, User, UserSession, utcnow
from ..permissions import ADMIN_ROLE
from ..security import (
    SESSION_COOKIE,
    _hash_token,
    audit,
    clear_session_cookie,
    client_ip,
    create_session,
    csrf_for,
    csrf_protect,
    hash_password,
    load_session,
    login_limiter,
    password_needs_rehash,
    password_problems,
    set_session_cookie,
    verify_password,
)
from ..startup import check_setup_token, consume_setup_token, needs_setup
from ..web import redirect, render

router = APIRouter()

GENERIC_LOGIN_ERROR = "Invalid email or password, or the account is locked or disabled."


def _pre_csrf(request: Request) -> str:
    """CSRF token for anonymous forms (login/setup), bound to a pre-session cookie."""
    return request.cookies.get("ft_pre", "")


def _anon_form(request: Request, template: str, ctx: dict | None = None, status_code: int = 200):
    import secrets

    pre = request.cookies.get("ft_pre") or secrets.token_urlsafe(32)
    ctx = dict(ctx or {}, csrf_token=csrf_for(pre))
    resp = render(request, template, ctx, status_code=status_code)
    resp.set_cookie("ft_pre", pre, httponly=True, samesite="strict",
                    secure=get_settings().secure_cookies, max_age=3600, path="/")
    return resp


def _check_pre_csrf(request: Request, token: str) -> bool:
    import hmac

    pre = request.cookies.get("ft_pre", "")
    return bool(pre and token and hmac.compare_digest(csrf_for(pre), token))


# --------------------------------------------------------------------------
# First-run setup
# --------------------------------------------------------------------------
@router.get("/setup")
def setup_form(request: Request, db: Session = Depends(get_db)):
    if not needs_setup(db):
        return redirect("/login")
    return _anon_form(request, "auth/setup.html")


@router.post("/setup")
def setup_submit(
    request: Request,
    setup_token: str = Form(""),
    display_name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    password2: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    if not needs_setup(db):
        return redirect("/login")
    errors = []
    if not _check_pre_csrf(request, csrf_token):
        errors.append("Form expired, please try again.")
    if not login_limiter.hit("setup:" + client_ip(request)):
        errors.append("Too many attempts. Wait a few minutes.")
    elif not check_setup_token(db, setup_token.strip()):
        errors.append("Setup token is incorrect. Check the container logs for the current token.")
    email = email.strip().lower()
    if "@" not in email or len(email) > 254:
        errors.append("Enter a valid email address.")
    if not display_name.strip():
        errors.append("Name is required.")
    if password != password2:
        errors.append("Passwords do not match.")
    errors += password_problems(password, email)
    if errors:
        return _anon_form(request, "auth/setup.html",
                          {"errors": errors, "email": email, "display_name": display_name}, 400)

    admin_role = db.scalar(select(Role).where(Role.name == ADMIN_ROLE))
    user = User(
        email=email, email_bidx=email_index(email), display_name=display_name.strip()[:100],
        password_hash=hash_password(password), role_id=admin_role.id, is_active=True,
        timezone="UTC", daily_email=False, email_hour=7,
    )
    db.add(user)
    consume_setup_token(db)
    db.flush()
    audit(db, "setup.admin_created", request, actor=user, target_user_id=user.id)
    db.commit()
    return redirect("/login", "Administrator account created. Please sign in.")


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------
@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    if needs_setup(db):
        return redirect("/setup")
    if load_session(db, request):
        return redirect("/")
    return _anon_form(request, "auth/login.html")


@router.post("/login")
def login_submit(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    s = get_settings()
    ip = client_ip(request)

    def fail(msg=GENERIC_LOGIN_ERROR):
        return _anon_form(request, "auth/login.html", {"errors": [msg], "email": email}, 400)

    if not _check_pre_csrf(request, csrf_token):
        return fail("Form expired, please try again.")
    if not login_limiter.hit("login:" + ip):
        return fail("Too many login attempts from your address. Wait a few minutes.")

    email_norm = email.strip().lower()[:254]
    user = db.scalar(select(User).where(User.email_bidx == email_index(email_norm))) if email_norm else None
    password_ok = verify_password(user.password_hash if user else None, password[:256])
    now = utcnow()

    if user is None:
        audit(db, "login.failed", request, detail="unknown account")
        db.commit()
        return fail()
    if user.locked_until and user.locked_until > now:
        audit(db, "login.locked", request, target_user_id=user.id)
        db.commit()
        return fail()
    if not password_ok or not user.is_active:
        if not password_ok:
            user.failed_logins += 1
            if user.failed_logins >= s.max_failed_logins:
                user.locked_until = now + dt.timedelta(minutes=s.lockout_minutes)
                user.failed_logins = 0
                audit(db, "user.locked_out", request, target_user_id=user.id)
        audit(db, "login.failed", request, target_user_id=user.id,
              detail="disabled" if password_ok else "bad password")
        db.commit()
        return fail()

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.failed_logins = 0
    user.locked_until = None

    # Discard any session presented with this request (prevents session fixation).
    old = request.cookies.get(SESSION_COOKIE)
    if old:
        db.query(UserSession).filter(UserSession.token_hash == _hash_token(old)).delete()

    token = create_session(db, user, request, pending_2fa=user.totp_enabled)
    if user.totp_enabled:
        audit(db, "login.password_ok_2fa_pending", request, actor=user)
        db.commit()
        resp = redirect("/login/2fa")
    else:
        user.last_login_at = now
        audit(db, "login.success", request, actor=user)
        db.commit()
        resp = redirect("/")
    set_session_cookie(resp, token)
    resp.delete_cookie("ft_pre", path="/")
    return resp


NO_STORE = {"Cache-Control": "no-store"}


def _json_error(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status, headers=NO_STORE)


@router.post("/login/passkey/options")
def passkey_login_options(request: Request, csrf_token: str = Form(""), db: Session = Depends(get_db)):
    """A fresh challenge for "Sign in with Face ID" (or the keyboard's passkey suggestion)."""
    if not _check_pre_csrf(request, csrf_token):
        return _json_error("This page expired. Reload it and try again.")
    if not login_limiter.hit("passkey:" + client_ip(request)):
        return _json_error("Too many sign-in attempts from your address. Wait a few minutes.", 429)
    opts = passkeys.authentication_options(db)
    db.commit()
    return Response(opts, media_type="application/json", headers=NO_STORE)


@router.post("/login/passkey")
def passkey_login(request: Request, credential: str = Form(""), csrf_token: str = Form(""),
                  db: Session = Depends(get_db)):
    """A passkey is both factors at once (this device, plus Face ID), so no password or 2FA code."""
    if not _check_pre_csrf(request, csrf_token):
        return _json_error("This page expired. Reload it and try again.")
    if not login_limiter.hit("login:" + client_ip(request)):
        return _json_error("Too many sign-in attempts from your address. Wait a few minutes.", 429)
    try:
        user, pk = passkeys.verify_authentication(db, credential)
    except passkeys.PasskeyError as exc:
        db.rollback()
        audit(db, "login.failed", request, detail="passkey")
        db.commit()
        return _json_error(str(exc))
    now = utcnow()
    if not user.is_active or (user.locked_until and user.locked_until > now):
        db.rollback()
        audit(db, "login.failed", request, target_user_id=user.id, detail="passkey: disabled or locked")
        db.commit()
        return _json_error("This account can't sign in right now. Ask an administrator.")
    old = request.cookies.get(SESSION_COOKIE)
    if old:
        db.query(UserSession).filter(UserSession.token_hash == _hash_token(old)).delete()
    token = create_session(db, user, request, pending_2fa=False)
    user.failed_logins = 0
    user.last_login_at = now
    audit(db, "login.success", request, actor=user, detail=f"passkey id={pk.id}")
    db.commit()
    resp = JSONResponse({"redirect": "/"}, headers=NO_STORE)
    set_session_cookie(resp, token)
    resp.delete_cookie("ft_pre", path="/")
    return resp


@router.get("/login/2fa")
def twofa_form(request: Request, db: Session = Depends(get_db)):
    auth = load_session(db, request, allow_pending_2fa=True)
    if not auth or not auth.session.pending_2fa:
        return redirect("/login")
    return render(request, "auth/2fa.html", {"csrf_token": auth.csrf})


def verify_totp(user: User, code: str) -> bool:
    """Accept the current, previous or next 30-second code, never the same one twice."""
    if not user.totp_secret:
        return False
    code = code.strip().replace(" ", "")
    totp = pyotp.TOTP(user.totp_secret)
    now_step = int(time.time()) // 30
    for step in (now_step - 1, now_step, now_step + 1):
        if user.totp_last_step is not None and step <= user.totp_last_step:
            continue
        if pyotp.utils.strings_equal(totp.at(step * 30), code):
            user.totp_last_step = step
            return True
    return False


@router.post("/login/2fa")
def twofa_submit(request: Request, code: str = Form(""), db: Session = Depends(get_db),
                 _=Depends(csrf_protect)):
    s = get_settings()
    auth = load_session(db, request, allow_pending_2fa=True)
    if not auth or not auth.session.pending_2fa:
        return redirect("/login")
    user = auth.user
    if not login_limiter.hit("2fa:" + client_ip(request)) or not verify_totp(user, code):
        user.failed_logins += 1
        if user.failed_logins >= s.max_failed_logins:
            user.locked_until = utcnow() + dt.timedelta(minutes=s.lockout_minutes)
            user.failed_logins = 0
            db.delete(auth.session)
            audit(db, "user.locked_out", request, target_user_id=user.id, detail="2fa")
            db.commit()
            resp = redirect("/login", "Too many failed attempts. Account locked temporarily.", "error")
            clear_session_cookie(resp)
            return resp
        audit(db, "login.2fa_failed", request, actor=user)
        db.commit()
        return render(request, "auth/2fa.html", {"csrf_token": auth.csrf, "errors": ["Invalid code."]}, 400)

    # Promote to a full session with a fresh token.
    db.delete(auth.session)
    token = create_session(db, user, request, pending_2fa=False)
    user.failed_logins = 0
    user.last_login_at = utcnow()
    audit(db, "login.success", request, actor=user, detail="2fa")
    db.commit()
    resp = redirect("/")
    set_session_cookie(resp, token)
    return resp


@router.post("/logout")
def logout(request: Request, push_endpoint: str = Form(""), db: Session = Depends(get_db),
           _=Depends(csrf_protect)):
    auth = load_session(db, request, allow_pending_2fa=True)
    if auth:
        if push_endpoint:  # a signed-out device stops getting this person's notifications
            from .push import endpoint_index

            sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint_bidx == endpoint_index(push_endpoint)))
            if sub is not None and sub.user_id == auth.user.id:
                db.delete(sub)
        audit(db, "logout", request, actor=auth.user)
        db.delete(auth.session)
        db.commit()
    resp = redirect("/login", "You have been signed out.")
    clear_session_cookie(resp)
    # Wipe pages and queued data this browser kept for offline use.
    resp.headers["Clear-Site-Data"] = '"cache", "storage"'
    return resp
