"""Live updates over Server-Sent Events.

The browser opens one EventSource to /api/events. Every couple of seconds the
stream reads the version counter of the ledger being viewed (bumped on every
write, by any user, worker or container) and sends a `change` event when it
moves. The page then refreshes its live regions in place.

The stream re-checks the session on every poll without extending it, so a
revoked, expired or idle session ends the stream with a `logout` event.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..db import SessionLocal
from ..models import LedgerVersion
from ..permissions import FINANCE_READ
from ..security import Auth, current_auth, load_session, resolve_ledger
from ..web import render

router = APIRouter()

POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 20.0


def _snapshot(request: Request) -> tuple[int, int] | None:
    """(owner_id, version) for the viewer's current ledger, or None if signed out."""
    with SessionLocal() as db:
        auth = load_session(db, request, touch=False)
        if auth is None or not auth.user.can(FINANCE_READ):
            return None
        ledger = resolve_ledger(db, auth)
        row = db.get(LedgerVersion, ledger.owner_id)
        return ledger.owner_id, row.version if row else 0


@router.get("/api/events")
async def events(request: Request):
    first = await run_in_threadpool(_snapshot, request)

    async def stream():
        if first is None:
            yield "event: logout\ndata: {}\n\n"
            return
        last = first
        yield f"retry: 5000\nevent: hello\ndata: {last[1]}\n\n"
        idle = 0.0
        while not await request.is_disconnected():
            await asyncio.sleep(POLL_SECONDS)
            idle += POLL_SECONDS
            snap = await run_in_threadpool(_snapshot, request)
            if snap is None:
                yield "event: logout\ndata: {}\n\n"
                return
            if snap != last:
                last = snap
                idle = 0.0
                yield f"event: change\ndata: {snap[1]}\n\n"
            elif idle >= HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.get("/more")
def more(request: Request, auth: Auth = Depends(current_auth)):
    """Full navigation list, used by the phone tab bar's More tab."""
    return render(request, "more.html")
