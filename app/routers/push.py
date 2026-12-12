"""Service worker, offline page and push notification subscriptions."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import push
from ..crypto import keyring
from ..db import get_db
from ..models import PushSubscription
from ..security import Auth, audit, csrf_protect, current_auth
from ..web import redirect, render

router = APIRouter()
STATIC = Path(__file__).resolve().parent.parent / "static"


def endpoint_index(endpoint: str) -> str:
    return keyring().blind_index(endpoint, "push.endpoint")


def device_label(ua: str) -> str:
    ua = ua or ""
    device = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android" if "Android" in ua
              else "Mac" if "Macintosh" in ua else "Windows" if "Windows" in ua else "Linux" if "Linux" in ua
              else "Device")
    browser = ("Edge" if "Edg/" in ua else "Firefox" if "Firefox" in ua else "Chrome" if "Chrome" in ua
               else "Safari" if "Safari" in ua else "Browser")
    return f"{browser} on {device}"


@router.get("/sw.js", include_in_schema=False)
def service_worker():
    # Served from the root so it can control every page; never cached so updates land quickly.
    return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@router.get("/offline", include_in_schema=False)
def offline(request: Request):
    return render(request, "offline.html", {})


@router.get("/push/key")
def vapid_key(auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    return {"key": push.public_key(db)}


@router.post("/push/subscribe", dependencies=[Depends(csrf_protect)])
def subscribe(request: Request, endpoint: str = Form(""), p256dh: str = Form(""), auth_key: str = Form(""),
              auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    if not push.valid_endpoint(endpoint) or not (20 <= len(p256dh) <= 200) or not (8 <= len(auth_key) <= 100):
        raise HTTPException(400, "That push subscription isn't from a supported browser push service.")
    bidx = endpoint_index(endpoint)
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint_bidx == bidx))
    if sub is not None and sub.user_id != auth.user.id:
        db.delete(sub)  # the device changed hands: the previous user stops getting its notifications
        db.flush()
        sub = None
    if sub is None:
        sub = PushSubscription(user_id=auth.user.id, endpoint=endpoint, endpoint_bidx=bidx, p256dh=p256dh,
                               auth=auth_key, label=device_label(request.headers.get("user-agent", "")))
        db.add(sub)
    else:
        sub.p256dh, sub.auth = p256dh, auth_key
    if auth.user.push_alerts is None:
        auth.user.push_alerts = True
    audit(db, "push.subscribed", request, actor=auth.user, detail=sub.label)
    db.commit()
    return {"ok": True}


@router.post("/push/unsubscribe", dependencies=[Depends(csrf_protect)])
def unsubscribe(request: Request, endpoint: str = Form(""), auth: Auth = Depends(current_auth),
                db: Session = Depends(get_db)):
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint_bidx == endpoint_index(endpoint)))
    if sub is not None and sub.user_id == auth.user.id:
        db.delete(sub)
        audit(db, "push.unsubscribed", request, actor=auth.user)
        db.commit()
    return {"ok": True}


@router.post("/push/{sub_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_device(sub_id: int, request: Request, auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    sub = db.get(PushSubscription, sub_id)
    if sub is None or sub.user_id != auth.user.id:
        raise HTTPException(404)
    db.delete(sub)
    audit(db, "push.unsubscribed", request, actor=auth.user)
    db.commit()
    return redirect("/account", "That device won't get notifications any more.")


@router.post("/push/settings", dependencies=[Depends(csrf_protect)])
def settings(request: Request, push_alerts: str = Form(""), auth: Auth = Depends(current_auth),
             db: Session = Depends(get_db)):
    auth.user.push_alerts = push_alerts == "on"
    db.commit()
    return redirect("/account", "Notification settings saved.")


@router.post("/push/test", dependencies=[Depends(csrf_protect)])
def test(request: Request, auth: Auth = Depends(current_auth), db: Session = Depends(get_db)):
    subs = list(db.scalars(select(PushSubscription).where(PushSubscription.user_id == auth.user.id)))
    if not subs:
        return redirect("/account", "Turn on notifications on this device first.", "error")
    ok = sum(push.send(db, s, "Notifications are on", "This is how budget alerts will look.", "/", "test")
             for s in subs)
    db.commit()
    if not ok:
        return redirect("/account", "The push service didn't accept the notification. Check the server logs.", "error")
    return redirect("/account", f"Test notification sent to {ok} device{'s' if ok != 1 else ''}.")
