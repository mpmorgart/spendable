from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo, available_timezones

import pyotp
import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import passkeys
from ..config import get_settings
from ..crypto import email_index
from ..db import get_db
from ..emailer import EmailNotConfigured, send_recap, send_summary
from ..models import LedgerShare, Passkey, PushSubscription, User, UserSession
from ..permissions import FINANCE_SHARE
from ..security import (
    Auth,
    audit,
    client_ip,
    csrf_protect,
    current_auth,
    end_user_sessions,
    hash_password,
    login_limiter,
    password_problems,
    require,
    verify_password,
)
from ..web import flash, redirect, render
from .auth import verify_totp

router = APIRouter()
TIMEZONES = sorted(available_timezones())


@router.get("/account")
def account_page(request: Request, auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    sessions = list(db.scalars(
        select(UserSession).where(UserSession.user_id == auth.user.id, UserSession.pending_2fa.is_(False))
        .order_by(UserSession.last_seen_at.desc())
    ))
    shares = list(db.scalars(select(LedgerShare).where(LedgerShare.owner_id == auth.user.id)))
    return render(request, "account/index.html", {
        "sessions": sessions, "shares": shares, "timezones": TIMEZONES,
        "current_hash": auth.session.token_hash,
        "require_2fa": get_settings().require_2fa_for_all,
        "base_url": get_settings().base_url.rstrip("/"),
        "push_devices": list(db.scalars(select(PushSubscription).where(PushSubscription.user_id == auth.user.id))),
        "passkeys": sorted(db.scalars(select(Passkey).where(Passkey.user_id == auth.user.id)),
                           key=lambda p: p.created_at),
    })


@router.post("/account/profile", dependencies=[Depends(csrf_protect)])
def update_profile(
    request: Request,
    display_name: str = Form(""),
    timezone: str = Form("UTC"),
    daily_email: str = Form(""),
    email_hour: int = Form(7),
    weekly_email: str = Form(""),
    monthly_email: str = Form(""),
    alert_email: str = Form(""),
    auth: Auth = Depends(current_auth),
    db: Session = Depends(get_db),
):
    user = auth.user
    if not display_name.strip() or len(display_name) > 100:
        return redirect("/account", "Name is required (max 100 characters).", "error")
    if timezone not in TIMEZONES:
        return redirect("/account", "Unknown time zone.", "error")
    if not 0 <= email_hour <= 23:
        return redirect("/account", "Email hour must be between 0 and 23.", "error")
    user.display_name = display_name.strip()
    user.timezone = timezone
    user.daily_email = daily_email == "on"
    user.email_hour = email_hour
    user.weekly_email = weekly_email == "on"
    user.monthly_email = monthly_email == "on"
    user.alert_email = alert_email == "on"
    audit(db, "account.profile_updated", request, actor=user, target_user_id=user.id)
    db.commit()
    return redirect("/account", "Profile saved.")


@router.post("/account/email/test", dependencies=[Depends(csrf_protect)])
def send_test_recap(request: Request, kind: str = Form(""), auth: Auth = Depends(current_auth),
                    db: Session = Depends(get_db)):
    today = dt.datetime.now(ZoneInfo(auth.user.timezone or "UTC")).date()
    try:
        if kind in ("weekly", "monthly"):
            send_summary(db, auth.user, today, kind)
            audit(db, "account.test_summary_sent", request, actor=auth.user, detail=kind)
            db.commit()
            return redirect("/account", f"{kind.title()} summary sent to your address.")
        send_recap(db, auth.user, today)
    except EmailNotConfigured as exc:
        return redirect("/account", str(exc), "error")
    except Exception:  # noqa: BLE001
        return redirect("/account", "Sending failed. Check SMTP settings and server logs.", "error")
    audit(db, "account.test_recap_sent", request, actor=auth.user)
    db.commit()
    return redirect("/account", "Recap email sent to your address.")


# --------------------------------------------------------------------------
# Password
# --------------------------------------------------------------------------
@router.get("/account/password")
def password_form(request: Request, auth: Auth = Depends(current_auth)):
    return render(request, "account/password.html")


@router.post("/account/password", dependencies=[Depends(csrf_protect)])
def password_submit(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    new_password2: str = Form(""),
    auth: Auth = Depends(current_auth),
    db: Session = Depends(get_db),
):
    user = auth.user
    errors = []
    if not verify_password(user.password_hash, current_password):
        errors.append("Current password is incorrect.")
    if new_password != new_password2:
        errors.append("New passwords do not match.")
    if new_password == current_password:
        errors.append("New password must be different.")
    errors += password_problems(new_password, user.email)
    if errors:
        return render(request, "account/password.html", {"errors": errors}, 400)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    end_user_sessions(db, user.id, except_hash=auth.session.token_hash)
    audit(db, "account.password_changed", request, actor=user, target_user_id=user.id)
    db.commit()
    return redirect("/account", "Password changed. Your other sessions were signed out.")


# --------------------------------------------------------------------------
# Two-factor authentication
# --------------------------------------------------------------------------
@router.get("/account/2fa")
def twofa_setup(request: Request, auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    user = auth.user
    if user.totp_enabled:
        return redirect("/account")
    if not user.totp_secret:
        user.totp_secret = pyotp.random_base32()
        db.commit()
    uri = pyotp.TOTP(user.totp_secret).provisioning_uri(
        name=user.email, issuer_name=get_settings().app_name
    )
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, dark="#111", light="#fff")
    return render(request, "account/2fa.html", {
        "qr": qr, "secret": user.totp_secret, "required": get_settings().require_2fa_for_all,
    })


@router.post("/account/2fa", dependencies=[Depends(csrf_protect)])
def twofa_enable(request: Request, code: str = Form(""), auth: Auth = Depends(current_auth),
                 db: Session = Depends(get_db)):
    user = auth.user
    if user.totp_enabled:
        return redirect("/account")
    if not verify_totp(user, code):
        db.commit()
        return redirect("/account/2fa", "That code was not valid. Try again.", "error")
    user.totp_enabled = True
    end_user_sessions(db, user.id, except_hash=auth.session.token_hash)
    audit(db, "account.2fa_enabled", request, actor=user, target_user_id=user.id)
    db.commit()
    return redirect("/account", "Two-factor authentication is now on.")


@router.post("/account/2fa/disable", dependencies=[Depends(csrf_protect)])
def twofa_disable(request: Request, password: str = Form(""), auth: Auth = Depends(current_auth),
                  db: Session = Depends(get_db)):
    user = auth.user
    if get_settings().require_2fa_for_all:
        return redirect("/account", "Two-factor authentication is required on this server.", "error")
    if not verify_password(user.password_hash, password):
        return redirect("/account", "Password is incorrect.", "error")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_step = None
    audit(db, "account.2fa_disabled", request, actor=user, target_user_id=user.id)
    db.commit()
    return redirect("/account", "Two-factor authentication turned off.")


# --------------------------------------------------------------------------
# Passkeys (Face ID)
# --------------------------------------------------------------------------
NO_STORE = {"Cache-Control": "no-store"}


@router.post("/account/passkeys/options", dependencies=[Depends(csrf_protect)])
def passkey_options(request: Request, password: str = Form(""), auth: Auth = Depends(current_auth),
                    db: Session = Depends(get_db)):
    """Step 1 of adding a passkey: confirm the password, so a borrowed or stolen session can't add one."""
    user = auth.user
    if not login_limiter.hit(f"passkey-add:{user.id}:{client_ip(request)}"):
        return JSONResponse({"error": "Too many attempts. Wait a few minutes."}, 429, headers=NO_STORE)
    if not verify_password(user.password_hash, password[:256]):
        audit(db, "account.passkey_password_failed", request, actor=user, target_user_id=user.id)
        db.commit()
        return JSONResponse({"error": "Password is incorrect."}, 400, headers=NO_STORE)
    try:
        opts = passkeys.registration_options(db, user)
    except passkeys.PasskeyError as exc:
        return JSONResponse({"error": str(exc)}, 400, headers=NO_STORE)
    db.commit()
    return Response(opts, media_type="application/json", headers=NO_STORE)


@router.post("/account/passkeys", dependencies=[Depends(csrf_protect)])
def passkey_add(request: Request, credential: str = Form(""), name: str = Form(""),
                auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    user = auth.user
    label = " ".join(name.split())[:60] or "Passkey"
    try:
        pk = passkeys.verify_registration(db, user, credential, label)
    except passkeys.PasskeyError as exc:
        db.rollback()
        return JSONResponse({"error": str(exc)}, 400, headers=NO_STORE)
    audit(db, "account.passkey_added", request, actor=user, target_user_id=user.id, detail=f"id={pk.id}")
    db.commit()
    resp = JSONResponse({"redirect": "/account"}, headers=NO_STORE)
    flash(resp, f"“{label}” added. Next time, sign in with Face ID.")
    return resp


@router.post("/account/passkeys/{passkey_id}/delete", dependencies=[Depends(csrf_protect)])
def passkey_delete(passkey_id: int, request: Request, auth: Auth = Depends(current_auth),
                   db: Session = Depends(get_db)):
    pk = db.get(Passkey, passkey_id)
    if pk is None or pk.user_id != auth.user.id:
        raise HTTPException(404)
    db.delete(pk)
    audit(db, "account.passkey_removed", request, actor=auth.user, target_user_id=auth.user.id,
          detail=f"id={passkey_id}")
    db.commit()
    return redirect("/account", "Passkey removed. It can't be used to sign in here anymore.")


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------
@router.post("/account/sessions/{session_id}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_session(session_id: int, request: Request, auth: Auth = Depends(current_auth),
                   db: Session = Depends(get_db)):
    sess = db.get(UserSession, session_id)
    if not sess or sess.user_id != auth.user.id:
        raise HTTPException(404)
    db.delete(sess)
    audit(db, "account.session_revoked", request, actor=auth.user)
    db.commit()
    if sess.token_hash == auth.session.token_hash:
        return redirect("/login")
    return redirect("/account", "Session signed out.")


@router.post("/account/sessions/revoke-others", dependencies=[Depends(csrf_protect)])
def revoke_other_sessions(request: Request, auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    end_user_sessions(db, auth.user.id, except_hash=auth.session.token_hash)
    audit(db, "account.sessions_revoked", request, actor=auth.user)
    db.commit()
    return redirect("/account", "All other sessions signed out.")


# --------------------------------------------------------------------------
# Sharing
# --------------------------------------------------------------------------
@router.post("/account/shares", dependencies=[Depends(csrf_protect)])
def add_share(
    request: Request,
    email: str = Form(""),
    level: str = Form("view"),
    auth: Auth = Depends(require(FINANCE_SHARE)),
    db: Session = Depends(get_db),
):
    if level not in ("view", "edit"):
        raise HTTPException(400)
    target = db.scalar(select(User).where(User.email_bidx == email_index(email.strip().lower())))
    # Same message whether or not the user exists, to avoid account enumeration.
    if not target or target.id == auth.user.id or not target.is_active:
        return redirect("/account", "Could not share with that address. Check it belongs to another active user.", "error")
    share = db.scalar(select(LedgerShare).where(
        LedgerShare.owner_id == auth.user.id, LedgerShare.grantee_id == target.id))
    if share:
        share.level = level
    else:
        db.add(LedgerShare(owner_id=auth.user.id, grantee_id=target.id, level=level))
    audit(db, "share.granted", request, actor=auth.user, target_user_id=target.id, detail=level)
    db.commit()
    return redirect("/account", "Access granted.")


@router.post("/account/shares/{share_id}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_share(share_id: int, request: Request, auth: Auth = Depends(current_auth),
                 db: Session = Depends(get_db)):
    share = db.get(LedgerShare, share_id)
    # Owners can revoke what they granted; grantees can leave a shared ledger.
    if not share or auth.user.id not in (share.owner_id, share.grantee_id):
        raise HTTPException(404)
    audit(db, "share.revoked", request, actor=auth.user,
          target_user_id=share.grantee_id if share.owner_id == auth.user.id else share.owner_id)
    db.delete(share)
    db.commit()
    return redirect("/account", "Access removed.")


@router.post("/ledger/switch", dependencies=[Depends(csrf_protect)])
def switch_ledger(request: Request, owner_id: int = Form(0), auth: Auth = Depends(current_auth),
                  db: Session = Depends(get_db)):
    if owner_id and owner_id != auth.user.id:
        share = db.scalar(select(LedgerShare).where(
            LedgerShare.owner_id == owner_id, LedgerShare.grantee_id == auth.user.id))
        if not share:
            raise HTTPException(403)
        auth.session.active_ledger_id = owner_id
    else:
        auth.session.active_ledger_id = None
    db.commit()
    return redirect("/")
