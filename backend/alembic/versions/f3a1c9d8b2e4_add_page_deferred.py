"""add page deferred and include_image flags

Revision ID: f3a1c9d8b2e4
Revises: dc85f5db5a34
Create Date: 2026-11-28 16:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f3a1c9d8b2e4'
down_revision: Union[str, None] = 'dc85f5db5a34'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('deferred', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('include_image', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.drop_column('include_image')
        batch_op.drop_column('deferred')
