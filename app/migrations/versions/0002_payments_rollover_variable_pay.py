"""payments rollover variable pay

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12 19:53:58.406023
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('occurrences',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.Text(), nullable=False),
    sa.Column('ref_id', sa.Integer(), nullable=False),
    sa.Column('due_date', sa.Text(), nullable=False),
    sa.Column('amount', sa.Text(), nullable=True),
    sa.Column('done_on', sa.Text(), nullable=False),
    sa.Column('principal', sa.Text(), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_occurrences_owner_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_occurrences'))
    )
    with op.batch_alter_table('occurrences', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_occurrences_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_occurrences_ref_id'), ['ref_id'], unique=False)

    with op.batch_alter_table('categories', schema=None) as batch_op:
        batch_op.add_column(sa.Column('rollover', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('rollover_since', sa.Text(), nullable=True))

    with op.batch_alter_table('paychecks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('variable', sa.Text(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('paychecks', schema=None) as batch_op:
        batch_op.drop_column('variable')

    with op.batch_alter_table('categories', schema=None) as batch_op:
        batch_op.drop_column('rollover_since')
        batch_op.drop_column('rollover')

    with op.batch_alter_table('occurrences', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_occurrences_ref_id'))
        batch_op.drop_index(batch_op.f('ix_occurrences_owner_id'))

    op.drop_table('occurrences')
