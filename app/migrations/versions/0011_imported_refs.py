"""bank transaction IDs already imported (OFX/QFX statements)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-24 20:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('imported_refs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('ref_bidx', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_imported_refs_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_imported_refs')),
    sa.UniqueConstraint('ref_bidx', name=op.f('uq_imported_refs_ref_bidx'))
    )
    op.create_index(op.f('ix_imported_refs_user_id'), 'imported_refs', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_imported_refs_user_id'), table_name='imported_refs')
    op.drop_table('imported_refs')
