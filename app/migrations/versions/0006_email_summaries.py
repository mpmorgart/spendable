"""email summaries

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12 20:21:09.564844
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('weekly_email', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('monthly_email', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('alert_email', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('last_weekly_date', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('last_monthly_date', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('last_alert_date', sa.Text(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('last_alert_date')
        batch_op.drop_column('last_monthly_date')
        batch_op.drop_column('last_weekly_date')
        batch_op.drop_column('alert_email')
        batch_op.drop_column('monthly_email')
        batch_op.drop_column('weekly_email')

