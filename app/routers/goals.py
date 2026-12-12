"""Savings goals: adding or taking out money by hand.

Creating, editing and deleting goals uses the shared CRUD routes in finance.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .. import budget
from ..db import get_db
from ..models import Goal
from ..security import Ledger, audit, csrf_protect, ledger_write
from ..web import FormError, parse_money, redirect, render
from .finance import user_today

router = APIRouter()


def _status(db: Session, ledger: Ledger, goal_id: int) -> tuple[Goal, budget.GoalStatus]:
    goal = db.get(Goal, goal_id)
    if goal is None or goal.owner_id != ledger.owner_id or not goal.active:
        raise HTTPException(404)
    data = budget.load_ledger(db, ledger.owner_id)
    st = next(s for s in budget.goal_statuses(data, user_today(ledger)) if s.id == goal.id)
    return goal, st


@router.get("/goals/{goal_id}/add")
def add_form(goal_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    _, st = _status(db, ledger, goal_id)
    return render(request, "finance/goal_add.html", {"st": st})


@router.post("/goals/{goal_id}/add", dependencies=[Depends(csrf_protect)])
async def add(goal_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    goal, st = _status(db, ledger, goal_id)
    form = await request.form()
    direction = form.get("direction") if form.get("direction") in ("add", "take") else "add"
    try:
        amount = parse_money(str(form.get("amount", "")), "Amount")
        if amount <= 0:
            raise FormError("Enter an amount more than zero.")
        if direction == "take" and amount > st.saved:
            raise FormError(f"You can take out at most ${st.saved:,.2f}.")
    except FormError as exc:
        return render(request, "finance/goal_add.html",
                      {"st": st, "errors": [str(exc)], "amount": form.get("amount"), "direction": direction}, 400)
    change = amount if direction == "add" else -amount
    goal.saved = (goal.saved or 0) + change
    audit(db, "goals.money", request, actor=ledger.auth.user,
          target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"id={goal.id}")
    db.commit()
    verb = "added to" if change > 0 else "taken out of"
    return redirect("/goals", f"${amount:,.2f} {verb} {goal.name}.")
