"""tags receipts tax lines

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12 20:08:55.434037
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('receipts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('transaction_id', sa.Integer(), nullable=False),
    sa.Column('filename', sa.Text(), nullable=False),
    sa.Column('content_type', sa.Text(), nullable=False),
    sa.Column('size', sa.Text(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_receipts_owner_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['transaction_id'], ['transactions.id'], name=op.f('fk_receipts_transaction_id_transactions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_receipts'))
    )
    with op.batch_alter_table('receipts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_receipts_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_receipts_transaction_id'), ['transaction_id'], unique=False)

    with op.batch_alter_table('bills', schema=None) as batch_op:
        batch_op.add_column(sa.Column('tax_line', sa.Text(), nullable=True))

    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('tags', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('notes', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('tax_line', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('split_group', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_transactions_split_group'), ['split_group'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_transactions_split_group'))
        batch_op.drop_column('split_group')
        batch_op.drop_column('tax_line')
        batch_op.drop_column('notes')
        batch_op.drop_column('tags')

    with op.batch_alter_table('bills', schema=None) as batch_op:
        batch_op.drop_column('tax_line')

    with op.batch_alter_table('receipts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_receipts_transaction_id'))
        batch_op.drop_index(batch_op.f('ix_receipts_owner_id'))

    op.drop_table('receipts')
