"""add entry page_breaks

Revision ID: b7e4a1f2c9d3
Revises: f3a1c9d8b2e4
Create Date: 2026-11-29 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7e4a1f2c9d3'
down_revision: Union[str, None] = 'f3a1c9d8b2e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('page_breaks', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('entries', schema=None) as batch_op:
        batch_op.drop_column('page_breaks')
