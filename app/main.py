"""FastAPI application entrypoint."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import get_settings
from .db import SessionLocal
from .routers import account, admin, auth, finance
from .security import LoginRequired, PasswordChangeRequired, TwoFactorSetupRequired
from .startup import init_db
from .web import render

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

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h["Content-Security-Policy"] = CSP
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    h["Cross-Origin-Opener-Policy"] = "same-origin"
    if not request.url.path.startswith("/static"):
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


@app.get("/healthz", include_in_schema=False)
def healthz():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return PlainTextResponse("ok")
