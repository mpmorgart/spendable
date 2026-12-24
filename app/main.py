"""FastAPI application entrypoint."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from .config import get_settings
from .db import SessionLocal
from .routers import (
    account,
    admin,
    auth,
    bulk,
    business,
    finance,
    goals,
    live,
    occurrences,
    push,
    receipts,
    recurring,
    tax,
    trends,
)
from .security import LoginRequired, PasswordChangeRequired, TwoFactorSetupRequired
from .startup import init_db
from .web import asset_version, render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db(issue_setup_token=True)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.include_router(auth.router)
app.include_router(account.router)
app.include_router(finance.router)
app.include_router(admin.router)
app.include_router(live.router)
app.include_router(occurrences.router)
app.include_router(goals.router)
app.include_router(receipts.router)
app.include_router(trends.router)
app.include_router(push.router)
app.include_router(tax.router)
app.include_router(business.router)
app.include_router(bulk.router)
app.include_router(recurring.router)

class Compress(GZipMiddleware):
    """Gzip pages, data and app files (often 5-8x smaller on a phone connection).

    Never the live-update stream, which must reach the browser as each event happens."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/api/events":
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(Compress, minimum_size=1024, compresslevel=6)

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)


MAX_REQUEST_BYTES = 12 * 1024 * 1024  # a 10 MB receipt plus the rest of the form


@app.middleware("http")
async def limit_body(request: Request, call_next):
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        length = 0
    if length > MAX_REQUEST_BYTES:
        return PlainTextResponse("That upload is too large (10 MB at most).", status_code=413)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    if "content-security-policy" not in h:  # receipt files set a stricter one
        h["Content-Security-Policy"] = CSP
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    h["Cross-Origin-Opener-Policy"] = "same-origin"
    path = request.url.path
    if path.startswith("/static/"):
        # A link carrying the file's current fingerprint never changes, so keep it a year.
        # Anything else (no or an old fingerprint) is checked with the server each time.
        v = request.query_params.get("v")
        if v and response.status_code == 200 and v == asset_version(path[len("/static/"):]):
            h["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            h["Cache-Control"] = "no-cache"
    elif "cache-control" not in h:
        h["Cache-Control"] = "no-store"
    if get_settings().secure_cookies:
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(PasswordChangeRequired)
async def _pw_required(request: Request, exc):
    return RedirectResponse("/account/password", status_code=303)


@app.exception_handler(TwoFactorSetupRequired)
async def _2fa_required(request: Request, exc):
    return RedirectResponse("/account/2fa", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: HTTPException):
    messages = {403: "Access denied", 404: "Not found", 400: "Bad request", 405: "Not allowed"}
    return render(
        request,
        "error.html",
        {"code": exc.status_code, "title": messages.get(exc.status_code, "Error"),
         "detail": exc.detail if isinstance(exc.detail, str) else ""},
        status_code=exc.status_code,
    )


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    """Lets "Add to Home Screen" install the app with its own icon, full screen."""
    name = get_settings().app_name
    return JSONResponse({
        "name": name,
        "short_name": name if len(name) <= 12 else name[:12],
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f2f6f7",
        "theme_color": "#047864",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        # Long-press the app icon (Android, and Chrome or Edge on a computer). iPhone doesn't
        # offer these for web apps; the Account page explains the Shortcuts app instead.
        "shortcuts": [
            {"name": "Add expense", "short_name": "Expense", "url": "/transactions/new",
             "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]},
            {"name": "Add business expense", "short_name": "Business", "url": "/quick/business-expense",
             "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]},
        ],
    }, media_type="application/manifest+json")


@app.get("/healthz", include_in_schema=False)
def healthz():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return PlainTextResponse("ok")
