"""User, role, audit and system administration.

Escalation rules enforced here:
* You can only manage a user whose permissions are a subset of your own
  (so a User Manager can never reset an Administrator's password).
* You can only assign a role, or grant a permission, that you hold yourself.
* You cannot disable, delete, or change the role of your own account here.
* The last active Administrator cannot be disabled, deleted or demoted.
"""
from __future__ import annotations

import secrets
import string

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crypto import email_index
from ..db import get_db
from ..emailer import send_email, smtp_configured
from ..models import AuditLog, Passkey, Role, User, UserSession, utcnow
from ..permissions import (
    ADMIN_ROLE,
    ALL_PERMISSIONS,
    AUDIT_READ,
    DEFAULT_ROLE,
    ROLES_MANAGE,
    SYSTEM_MANAGE,
    USERS_ASSIGN_ROLE,
    USERS_CREATE,
    USERS_DELETE,
    USERS_DISABLE,
    USERS_READ,
    USERS_RESET,
    USERS_UPDATE,
)
from ..security import Auth, audit, csrf_protect, end_user_sessions, hash_password, require
from ..web import redirect, render

router = APIRouter(prefix="/admin")


def _temp_password() -> str:
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(16))
    return f"{core}-{secrets.randbelow(90) + 10}!"


def _can_manage(actor: User, target: User) -> bool:
    return target.permissions <= actor.permissions


def _assignable_roles(db: Session, actor: User) -> list[Role]:
    return [r for r in db.scalars(select(Role).order_by(Role.name)) if r.permission_set <= actor.permissions]


def _active_admin_count(db: Session) -> int:
    return db.scalar(
        select(func.count()).select_from(User).join(Role)
        .where(Role.name == ADMIN_ROLE, User.is_active.is_(True))
    ) or 0


def _target(db: Session, actor: User, user_id: int, allow_self: bool = False) -> User:
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404)
    if target.id == actor.id and not allow_self:
        raise HTTPException(400, "Use the Account page to change your own account.")
    if not _can_manage(actor, target):
        raise HTTPException(403, "That user has permissions you don't have.")
    return target


def _is_last_admin(db: Session, user: User) -> bool:
    return user.role.name == ADMIN_ROLE and user.is_active and _active_admin_count(db) <= 1


# --------------------------------------------------------------------------
# Users
# --------------------------------------------------------------------------
@router.get("/users")
def users(request: Request, auth: Auth = Depends(require(USERS_READ)), db: Session = Depends(get_db)):
    all_users = sorted(db.scalars(select(User)), key=lambda u: u.display_name.lower())
    session_counts = dict(db.execute(
        select(UserSession.user_id, func.count()).where(UserSession.pending_2fa.is_(False))
        .group_by(UserSession.user_id)).all())
    return render(request, "admin/users.html", {
        "users": all_users, "session_counts": session_counts,
        "manageable": {u.id for u in all_users if _can_manage(auth.user, u) and u.id != auth.user.id},
        "now_utc": utcnow(),
    })


@router.get("/users/new")
def new_user(request: Request, auth: Auth = Depends(require(USERS_CREATE)), db: Session = Depends(get_db)):
    return render(request, "admin/user_form.html", {
        "target": None, "roles": _assignable_roles(db, auth.user),
        "can_assign": auth.user.can(USERS_ASSIGN_ROLE), "default_role": DEFAULT_ROLE,
    })


@router.post("/users/new", dependencies=[Depends(csrf_protect)])
def create_user(
    request: Request,
    display_name: str = Form(""),
    email: str = Form(""),
    role_id: int = Form(0),
    auth: Auth = Depends(require(USERS_CREATE)),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    if "@" not in email or len(email) > 254 or not display_name.strip() or len(display_name) > 100:
        return redirect("/admin/users/new", "Enter a name and a valid email address.", "error")
    if db.scalar(select(User).where(User.email_bidx == email_index(email))):
        return redirect("/admin/users/new", "A user with that email already exists.", "error")

    role = db.get(Role, role_id) if auth.user.can(USERS_ASSIGN_ROLE) else None
    if role is None:
        role = db.scalar(select(Role).where(Role.name == DEFAULT_ROLE))
    if not role.permission_set <= auth.user.permissions:
        raise HTTPException(403, "You cannot assign a role with more access than your own.")

    temp = _temp_password()
    user = User(
        email=email, email_bidx=email_index(email), display_name=display_name.strip(),
        password_hash=hash_password(temp), role_id=role.id, is_active=True, must_change_password=True,
        timezone="UTC", daily_email=False, email_hour=7,
    )
    db.add(user)
    db.flush()
    audit(db, "user.created", request, actor=auth.user, target_user_id=user.id, detail=f"role={role.name}")
    db.commit()
    return render(request, "admin/temp_password.html", {"target": user, "temp": temp, "created": True})


@router.get("/users/{user_id}")
def edit_user(user_id: int, request: Request, auth: Auth = Depends(require(USERS_READ)), db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404)
    sessions = list(db.scalars(select(UserSession).where(
        UserSession.user_id == target.id, UserSession.pending_2fa.is_(False))))
    return render(request, "admin/user_form.html", {
        "target": target, "roles": _assignable_roles(db, auth.user), "sessions": sessions,
        "passkeys": list(db.scalars(select(Passkey).where(Passkey.user_id == target.id))),
        "can_assign": auth.user.can(USERS_ASSIGN_ROLE),
        "manageable": _can_manage(auth.user, target) and target.id != auth.user.id,
    })


@router.post("/users/{user_id}", dependencies=[Depends(csrf_protect)])
def update_user(
    user_id: int,
    request: Request,
    display_name: str = Form(""),
    email: str = Form(""),
    role_id: int = Form(0),
    auth: Auth = Depends(require(USERS_UPDATE)),
    db: Session = Depends(get_db),
):
    target = _target(db, auth.user, user_id)
    email = email.strip().lower()
    if "@" not in email or len(email) > 254 or not display_name.strip() or len(display_name) > 100:
        return redirect(f"/admin/users/{user_id}", "Enter a name and a valid email address.", "error")
    other = db.scalar(select(User).where(User.email_bidx == email_index(email)))
    if other and other.id != target.id:
        return redirect(f"/admin/users/{user_id}", "Another user already has that email.", "error")
    changes = []
    if target.email != email:
        changes.append("email")
    target.display_name = display_name.strip()
    target.email = email
    target.email_bidx = email_index(email)

    if role_id and role_id != target.role_id:
        if not auth.user.can(USERS_ASSIGN_ROLE):
            raise HTTPException(403, "You cannot change roles.")
        role = db.get(Role, role_id)
        if role is None or not role.permission_set <= auth.user.permissions:
            raise HTTPException(403, "You cannot assign a role with more access than your own.")
        if _is_last_admin(db, target) and role.name != ADMIN_ROLE:
            return redirect(f"/admin/users/{user_id}", "Cannot demote the last active Administrator.", "error")
        changes.append(f"role {target.role.name} -> {role.name}")
        target.role_id = role.id
        end_user_sessions(db, target.id)  # force re-login with new permissions
    audit(db, "user.updated", request, actor=auth.user, target_user_id=target.id, detail=", ".join(changes) or None)
    db.commit()
    return redirect(f"/admin/users/{user_id}", "User saved.")


@router.post("/users/{user_id}/toggle", dependencies=[Depends(csrf_protect)])
def toggle_user(user_id: int, request: Request, auth: Auth = Depends(require(USERS_DISABLE)),
                db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    if target.is_active and _is_last_admin(db, target):
        return redirect(f"/admin/users/{user_id}", "Cannot disable the last active Administrator.", "error")
    target.is_active = not target.is_active
    if not target.is_active:
        end_user_sessions(db, target.id)
    else:
        target.failed_logins = 0
        target.locked_until = None
    audit(db, "user.enabled" if target.is_active else "user.disabled", request, actor=auth.user,
          target_user_id=target.id)
    db.commit()
    return redirect(f"/admin/users/{user_id}", "User enabled." if target.is_active else "User disabled and signed out.")


@router.post("/users/{user_id}/unlock", dependencies=[Depends(csrf_protect)])
def unlock_user(user_id: int, request: Request, auth: Auth = Depends(require(USERS_DISABLE)),
                db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    target.failed_logins = 0
    target.locked_until = None
    audit(db, "user.unlocked", request, actor=auth.user, target_user_id=target.id)
    db.commit()
    return redirect(f"/admin/users/{user_id}", "Lockout cleared.")


@router.post("/users/{user_id}/sessions/revoke", dependencies=[Depends(csrf_protect)])
def revoke_user_sessions(user_id: int, request: Request, auth: Auth = Depends(require(USERS_DISABLE)),
                         db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    end_user_sessions(db, target.id)
    audit(db, "user.sessions_revoked", request, actor=auth.user, target_user_id=target.id)
    db.commit()
    return redirect(f"/admin/users/{user_id}", "All sessions for this user were signed out.")


@router.post("/users/{user_id}/reset-password", dependencies=[Depends(csrf_protect)])
def reset_password(user_id: int, request: Request, auth: Auth = Depends(require(USERS_RESET)),
                   db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    temp = _temp_password()
    target.password_hash = hash_password(temp)
    target.must_change_password = True
    target.failed_logins = 0
    target.locked_until = None
    end_user_sessions(db, target.id)
    audit(db, "user.password_reset", request, actor=auth.user, target_user_id=target.id)
    db.commit()
    return render(request, "admin/temp_password.html", {"target": target, "temp": temp, "created": False})


@router.post("/users/{user_id}/reset-2fa", dependencies=[Depends(csrf_protect)])
def reset_2fa(user_id: int, request: Request, auth: Auth = Depends(require(USERS_RESET)),
              db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    target.totp_enabled = False
    target.totp_secret = None
    target.totp_last_step = None
    end_user_sessions(db, target.id)
    audit(db, "user.2fa_reset", request, actor=auth.user, target_user_id=target.id)
    db.commit()
    return redirect(f"/admin/users/{user_id}", "Two-factor authentication reset.")


@router.post("/users/{user_id}/reset-passkeys", dependencies=[Depends(csrf_protect)])
def reset_passkeys(user_id: int, request: Request, auth: Auth = Depends(require(USERS_RESET)),
                   db: Session = Depends(get_db)):
    """For a lost or stolen phone: every passkey stops working and the user is signed out everywhere."""
    target = _target(db, auth.user, user_id)
    n = 0
    for pk in db.scalars(select(Passkey).where(Passkey.user_id == target.id)):
        db.delete(pk)
        n += 1
    end_user_sessions(db, target.id)
    audit(db, "user.passkeys_reset", request, actor=auth.user, target_user_id=target.id, detail=f"removed={n}")
    db.commit()
    return redirect(f"/admin/users/{user_id}", f"Removed {n} passkey{'s' if n != 1 else ''} and signed them out.")


@router.post("/users/{user_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_user(user_id: int, request: Request, confirm: str = Form(""),
                auth: Auth = Depends(require(USERS_DELETE)), db: Session = Depends(get_db)):
    target = _target(db, auth.user, user_id)
    if confirm.strip().lower() != target.email:
        return redirect(f"/admin/users/{user_id}", "Type the user's email address to confirm deletion.", "error")
    if _is_last_admin(db, target):
        return redirect(f"/admin/users/{user_id}", "Cannot delete the last active Administrator.", "error")
    audit(db, "user.deleted", request, actor=auth.user, detail=f"user id={target.id}")
    db.delete(target)
    db.commit()
    return redirect("/admin/users", "User and all of their data deleted.")


# --------------------------------------------------------------------------
# Roles
# --------------------------------------------------------------------------
@router.get("/roles")
def roles(request: Request, auth: Auth = Depends(require(ROLES_MANAGE)), db: Session = Depends(get_db)):
    all_roles = list(db.scalars(select(Role).order_by(Role.name)))
    counts = dict(db.execute(select(User.role_id, func.count()).group_by(User.role_id)).all())
    return render(request, "admin/roles.html", {"roles": all_roles, "counts": counts})


@router.get("/roles/new")
def new_role(request: Request, auth: Auth = Depends(require(ROLES_MANAGE))):
    return render(request, "admin/role_form.html", {"role": None})


@router.get("/roles/{role_id}")
def edit_role(role_id: int, request: Request, auth: Auth = Depends(require(ROLES_MANAGE)),
              db: Session = Depends(get_db)):
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(404)
    return render(request, "admin/role_form.html", {"role": role})


async def _save_role(request: Request, auth: Auth, db: Session, role: Role | None):
    form = await request.form()
    name = (form.get("name") or "").strip()
    description = (form.get("description") or "").strip()[:300]
    perms = {p for p in form.getlist("permissions") if p in ALL_PERMISSIONS}
    if not perms <= auth.user.permissions:
        raise HTTPException(403, "You cannot grant permissions you don't have.")
    back = f"/admin/roles/{role.id}" if role else "/admin/roles/new"
    if not name or len(name) > 64:
        return redirect(back, "Role name is required (max 64 characters).", "error")
    existing = db.scalar(select(Role).where(Role.name == name))
    if existing and (role is None or existing.id != role.id):
        return redirect(back, "A role with that name already exists.", "error")
    if role is None:
        role = Role(name=name, is_system=False)
        db.add(role)
        action = "role.created"
    else:
        if role.name == ADMIN_ROLE:
            raise HTTPException(400, "The Administrator role cannot be changed.")
        if role.is_system and name != role.name:
            return redirect(back, "Built-in roles cannot be renamed.", "error")
        role.name = name
        action = "role.updated"
        # Members of this role must sign in again to pick up the new permissions.
        for uid in db.scalars(select(User.id).where(User.role_id == role.id)):
            end_user_sessions(db, uid, except_hash=auth.session.token_hash)
    role.description = description or None
    role.permissions = ",".join(sorted(perms))
    db.flush()
    audit(db, action, request, actor=auth.user, detail=f"{name}: {role.permissions}")
    db.commit()
    return redirect("/admin/roles", "Role saved.")


@router.post("/roles/new", dependencies=[Depends(csrf_protect)])
async def create_role(request: Request, auth: Auth = Depends(require(ROLES_MANAGE)), db: Session = Depends(get_db)):
    return await _save_role(request, auth, db, None)


@router.post("/roles/{role_id}", dependencies=[Depends(csrf_protect)])
async def update_role(role_id: int, request: Request, auth: Auth = Depends(require(ROLES_MANAGE)),
                      db: Session = Depends(get_db)):
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(404)
    return await _save_role(request, auth, db, role)


@router.post("/roles/{role_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_role(role_id: int, request: Request, auth: Auth = Depends(require(ROLES_MANAGE)),
                db: Session = Depends(get_db)):
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(404)
    if role.is_system:
        return redirect("/admin/roles", "Built-in roles cannot be deleted.", "error")
    if db.scalar(select(func.count()).select_from(User).where(User.role_id == role.id)):
        return redirect("/admin/roles", "Move this role's users to another role first.", "error")
    audit(db, "role.deleted", request, actor=auth.user, detail=role.name)
    db.delete(role)
    db.commit()
    return redirect("/admin/roles", "Role deleted.")


# --------------------------------------------------------------------------
# Audit log and system
# --------------------------------------------------------------------------
@router.get("/audit")
def audit_log(request: Request, auth: Auth = Depends(require(AUDIT_READ)), db: Session = Depends(get_db)):
    try:
        page = max(int(request.query_params.get("page", 1)), 1)
    except ValueError:
        page = 1
    per = 100
    entries = list(db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).offset((page - 1) * per).limit(per + 1)))
    names = {u.id: u.display_name for u in db.scalars(select(User))}
    return render(request, "admin/audit.html", {
        "entries": entries[:per], "names": names, "page": page, "has_next": len(entries) > per,
    })


@router.get("/system")
def system(request: Request, auth: Auth = Depends(require(SYSTEM_MANAGE))):
    s = get_settings()
    return render(request, "admin/system.html", {
        "smtp_ok": smtp_configured(), "s": s,
    })


@router.post("/system/test-email", dependencies=[Depends(csrf_protect)])
def test_email(request: Request, auth: Auth = Depends(require(SYSTEM_MANAGE)), db: Session = Depends(get_db)):
    try:
        send_email(auth.user.email, f"{get_settings().app_name} SMTP test",
                   "This is a test message. Your SMTP settings work.")
    except Exception as exc:  # noqa: BLE001
        return redirect("/admin/system", f"Sending failed: {type(exc).__name__}. See server logs.", "error")
    audit(db, "system.test_email", request, actor=auth.user)
    db.commit()
    return redirect("/admin/system", "Test email sent to your address.")
