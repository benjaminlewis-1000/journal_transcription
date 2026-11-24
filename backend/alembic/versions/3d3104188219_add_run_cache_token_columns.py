"""add run cache token columns

Revision ID: 3d3104188219
Revises: 46e8b1329a87
Create Date: 2026-11-24 08:19:45.131731

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '3d3104188219'
down_revision: Union[str, None] = '46e8b1329a87'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('tokens_cache_write', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('tokens_cache_read', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.drop_column('tokens_cache_read')
        batch_op.drop_column('tokens_cache_write')
