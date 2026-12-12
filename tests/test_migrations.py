"""The migrations must build exactly the schema the models describe."""
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext


def test_models_match_migrations(app_env):
    from app.db import Base, engine
    from app.migrate import compare_type

    with engine().connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": compare_type})
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == [], f"Model changes without a migration: {diff}. Run: python -m app.cli make-migration <message>"
