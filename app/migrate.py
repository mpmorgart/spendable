"""Schema migrations (Alembic), run automatically at startup.

The app and scheduler containers both start at once, so on PostgreSQL the
upgrade runs under an advisory lock: one process migrates, the other waits.
"""
from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import LargeBinary, Text, inspect, text

from .crypto import EncryptedBlob, _Encrypted
from .db import engine

MIGRATIONS = Path(__file__).parent / "migrations"
LOCK_ID = 0x46696E54  # arbitrary, stable
BASELINE = "0001"


def render_item(type_, obj, autogen_context):
    """Encrypted columns hold ciphertext, so migrations declare them as plain TEXT."""
    if type_ == "type" and isinstance(obj, _Encrypted):
        return "sa.Text()"
    if type_ == "type" and isinstance(obj, EncryptedBlob):
        return "sa.LargeBinary()"
    return False


def compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):
    if isinstance(metadata_type, _Encrypted):
        return not isinstance(inspected_type, Text)
    if isinstance(metadata_type, EncryptedBlob):
        return not isinstance(inspected_type, LargeBinary)
    return None


def alembic_config(connection=None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.attributes["connection"] = connection
    return cfg


def upgrade() -> None:
    eng = engine()
    with eng.connect() as conn:
        pg = conn.dialect.name == "postgresql"
        if pg:
            conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_ID})
            conn.commit()
        try:
            cfg = alembic_config(conn)
            tables = set(inspect(conn).get_table_names())
            if "users" in tables and "alembic_version" not in tables:
                # Created before migrations existed: it matches the baseline schema.
                command.stamp(cfg, BASELINE)
            command.upgrade(cfg, "head")
            conn.commit()
        finally:
            if pg:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_ID})
                conn.commit()


def make_revision(message: str) -> None:
    """Developer helper: python -m app.cli make-migration "message" (autogenerate against the current DB)."""
    eng = engine()
    with eng.connect() as conn:
        command.revision(alembic_config(conn), message=message, autogenerate=True)
