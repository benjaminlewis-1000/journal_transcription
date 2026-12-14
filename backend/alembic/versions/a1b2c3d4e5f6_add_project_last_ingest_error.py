"""add project last_ingest_error and last_ingest_error_at

Revision ID: a1b2c3d4e5f6
Revises: c1d8e5f6a7b2
Create Date: 2026-12-14 20:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, None] = 'c1d8e5f6a7b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.add_column(sa.Column('last_ingest_error', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('last_ingest_error_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_column('last_ingest_error_at')
        batch_op.drop_column('last_ingest_error')
