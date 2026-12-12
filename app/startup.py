"""Database initialisation, role seeding and first-run setup token."""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets

from sqlalchemy import func, select

from . import models  # noqa: F401  (registers tables)
from .crypto import keyring
from .db import Base, SessionLocal, engine
from .models import AppSetting, Role, User
from .permissions import ALL_PERMISSIONS, BUILTIN_ROLES

log = logging.getLogger("finance_tracker")

SETUP_TOKEN_KEY = "setup_token_hash"


def init_db(issue_setup_token: bool = False) -> None:
    keyring()  # fail fast if the encryption key is missing or invalid
    Base.metadata.create_all(engine())
    with SessionLocal() as db:
        for name, (desc, perms) in BUILTIN_ROLES.items():
            role = db.scalar(select(Role).where(Role.name == name))
            if role is None:
                db.add(Role(name=name, description=desc, is_system=True,
                            permissions=",".join(sorted(perms))))
            else:
                # Drop permissions that no longer exist in the catalogue.
                role.permissions = ",".join(sorted(p for p in role.permission_set if p in ALL_PERMISSIONS))
        db.commit()

        if issue_setup_token and needs_setup(db):
            token = secrets.token_urlsafe(24)
            setting = db.get(AppSetting, SETUP_TOKEN_KEY) or AppSetting(key=SETUP_TOKEN_KEY, value="")
            setting.value = hashlib.sha256(token.encode()).hexdigest()
            db.merge(setting)
            db.commit()
            banner = "=" * 72
            log.warning(
                "\n%s\nNo users exist yet. Open /setup and enter this one-time setup token:\n\n    %s\n\n%s",
                banner, token, banner,
            )


def needs_setup(db) -> bool:
    return (db.scalar(select(func.count()).select_from(User)) or 0) == 0


def check_setup_token(db, token: str) -> bool:
    setting = db.get(AppSetting, SETUP_TOKEN_KEY)
    if not setting or not token:
        return False
    return hmac.compare_digest(setting.value, hashlib.sha256(token.encode()).hexdigest())


def consume_setup_token(db) -> None:
    setting = db.get(AppSetting, SETUP_TOKEN_KEY)
    if setting:
        db.delete(setting)
