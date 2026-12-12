"""Alembic environment.

Migrations run from app.startup.init_db (see app/migrate.py), which passes an
open connection in config.attributes. Encrypted columns are plain TEXT in the
database (they hold ciphertext), so they are rendered as sa.Text().
"""
from __future__ import annotations

from alembic import context

from app import models  # noqa: F401  (registers tables)
from app.db import Base
from app.migrate import compare_type, render_item

target_metadata = Base.metadata


def run_migrations_online() -> None:
    connection = context.config.attributes["connection"]
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_item=render_item,
        compare_type=compare_type,
        render_as_batch=True,  # SQLite cannot ALTER most things in place
    )
    with context.begin_transaction():
        context.run_migrations()


run_migrations_online()
