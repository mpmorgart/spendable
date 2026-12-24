"""Template rendering, flash messages and form helpers shared by routers."""
from __future__ import annotations

import datetime as dt
import hashlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from .config import get_settings
from .models import LedgerShare
from .permissions import ALL_PERMISSIONS
from .security import mask_csrf

STATIC_DIR = Path(__file__).parent / "static"
_asset_versions: dict[str, str] = {}


def asset_version(name: str) -> str:
    """Short fingerprint of a static file's contents, read once per process."""
    if name not in _asset_versions:
        path = (STATIC_DIR / name).resolve()
        if not path.is_relative_to(STATIC_DIR.resolve()) or not path.is_file():
            return ""
        _asset_versions[name] = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    return _asset_versions[name]


def asset_url(name: str) -> str:
    """/static/<name>?v=<fingerprint>: browsers may keep it for a year, since a change
    to the file changes the link."""
    v = asset_version(name)
    return f"/static/{name}?v={v}" if v else f"/static/{name}"


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _money(v) -> str:
    if v is None:
        return ""
    v = Decimal(v)
    return f"${v:,.2f}" if v >= 0 else f"-${-v:,.2f}"


templates.env.filters["money"] = _money
templates.env.globals["app_name"] = lambda: get_settings().app_name
templates.env.globals["ALL_PERMISSIONS"] = ALL_PERMISSIONS
# When the page was made: shown in the offline banner when the page comes from this device's cache.
templates.env.globals["asset"] = asset_url
templates.env.globals["rendered_at"] = lambda: dt.datetime.now(dt.UTC).isoformat()

FLASH_COOKIE = "ft_flash"


def render(request: Request, template: str, ctx: dict | None = None, status_code: int = 200) -> HTMLResponse:
    ctx = dict(ctx or {})
    auth = getattr(request.state, "auth", None)
    ctx.setdefault("auth", auth)
    ctx.setdefault("user", auth.user if auth else None)
    ctx.setdefault("csrf_token", auth.csrf if auth else ctx.get("csrf_token", ""))
    ctx.setdefault("ledger", getattr(request.state, "ledger", None))
    ctx.setdefault("today", dt.date.today())
    flash = request.cookies.get(FLASH_COOKIE)
    if flash:
        kind, _, msg = unquote(flash).partition("|")
        ctx.setdefault("flash", {"kind": kind, "msg": msg[:300]})
    if auth:
        db = getattr(request.state, "db", None)
        if db is not None:
            ctx.setdefault(
                "shared_ledgers",
                list(db.scalars(select(LedgerShare).where(LedgerShare.grantee_id == auth.user.id))),
            )
    if ctx.get("csrf_token"):
        ctx["csrf_token"] = mask_csrf(ctx["csrf_token"])   # different on every page (BREACH)
    response = templates.TemplateResponse(request, template, ctx, status_code=status_code)
    if flash:
        response.delete_cookie(FLASH_COOKIE, path="/")
    return response


def redirect(url: str, msg: str | None = None, kind: str = "ok") -> RedirectResponse:
    if not url.startswith("/") or url.startswith("//"):
        url = "/"
    resp = RedirectResponse(url, status_code=303)
    if msg:
        flash(resp, msg, kind)
    return resp


def flash(resp, msg: str, kind: str = "ok") -> None:
    """A one-time message shown on the next page load."""
    resp.set_cookie(
        FLASH_COOKIE, quote(f"{kind}|{msg}"), max_age=60, httponly=True,
        samesite="strict", secure=get_settings().secure_cookies, path="/",
    )


class FormError(ValueError):
    pass


def parse_money(value: str, label: str, allow_negative: bool = False) -> Decimal:
    try:
        v = Decimal((value or "").replace(",", "").replace("$", "").strip())
    except InvalidOperation as exc:
        raise FormError(f"{label} must be a number.") from exc
    if not v.is_finite() or abs(v) > Decimal("1000000000"):
        raise FormError(f"{label} is out of range.")
    if v < 0 and not allow_negative:
        raise FormError(f"{label} cannot be negative.")
    return v.quantize(Decimal("0.01"))


def parse_date(value: str, label: str) -> dt.date:
    try:
        d = dt.date.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise FormError(f"{label} must be a valid date.") from exc
    if not (1970 <= d.year <= 2200):
        raise FormError(f"{label} is out of range.")
    return d


def clean_text(value: str, label: str, required: bool = True, max_len: int = 200) -> str | None:
    v = (value or "").strip()
    if required and not v:
        raise FormError(f"{label} is required.")
    if len(v) > max_len:
        raise FormError(f"{label} must be at most {max_len} characters.")
    return v or None
