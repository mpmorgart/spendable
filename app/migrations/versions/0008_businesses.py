"""businesses: separate books, brand and sharing per business

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('businesses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('short_name', sa.Text(), nullable=True),
    sa.Column('color', sa.Text(), nullable=False),
    sa.Column('logo', sa.LargeBinary(), nullable=True),
    sa.Column('logo_type', sa.Text(), nullable=True),
    sa.Column('logo_version', sa.Integer(), nullable=False),
    sa.Column('active', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_businesses_owner_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_businesses'))
    )
    with op.batch_alter_table('businesses', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_businesses_owner_id'), ['owner_id'], unique=False)

    op.create_table('business_shares',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('business_id', sa.Integer(), nullable=False),
    sa.Column('grantee_id', sa.Integer(), nullable=False),
    sa.Column('level', sa.String(length=8), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['business_id'], ['businesses.id'], name=op.f('fk_business_shares_business_id_businesses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['grantee_id'], ['users.id'], name=op.f('fk_business_shares_grantee_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_business_shares')),
    sa.UniqueConstraint('business_id', 'grantee_id', name=op.f('uq_business_shares_business_id'))
    )
    with op.batch_alter_table('business_shares', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_business_shares_business_id'), ['business_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_business_shares_grantee_id'), ['grantee_id'], unique=False)

    op.create_table('business_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('business_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.Text(), nullable=False),
    sa.Column('date', sa.Text(), nullable=False),
    sa.Column('amount', sa.Text(), nullable=True),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('party', sa.Text(), nullable=True),
    sa.Column('tax_line', sa.Text(), nullable=True),
    sa.Column('status', sa.Text(), nullable=True),
    sa.Column('paid_on', sa.Text(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['business_id'], ['businesses.id'], name=op.f('fk_business_entries_business_id_businesses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_business_entries_created_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_business_entries'))
    )
    with op.batch_alter_table('business_entries', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_business_entries_business_id'), ['business_id'], unique=False)

    op.create_table('business_receipts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('business_id', sa.Integer(), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('filename', sa.Text(), nullable=False),
    sa.Column('content_type', sa.Text(), nullable=False),
    sa.Column('size', sa.Text(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['business_id'], ['businesses.id'], name=op.f('fk_business_receipts_business_id_businesses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['entry_id'], ['business_entries.id'], name=op.f('fk_business_receipts_entry_id_business_entries'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_business_receipts'))
    )
    with op.batch_alter_table('business_receipts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_business_receipts_business_id'), ['business_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_business_receipts_entry_id'), ['entry_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('business_receipts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_business_receipts_entry_id'))
        batch_op.drop_index(batch_op.f('ix_business_receipts_business_id'))
    op.drop_table('business_receipts')
    with op.batch_alter_table('business_entries', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_business_entries_business_id'))
    op.drop_table('business_entries')
    with op.batch_alter_table('business_shares', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_business_shares_grantee_id'))
        batch_op.drop_index(batch_op.f('ix_business_shares_business_id'))
    op.drop_table('business_shares')
    with op.batch_alter_table('businesses', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_businesses_owner_id'))
    op.drop_table('businesses')
