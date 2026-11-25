"""add scan human_reviewed gate

Revision ID: 31d7a6602135
Revises: 3d3104188219
Create Date: 2026-11-24 09:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '31d7a6602135'
down_revision: Union[str, None] = '3d3104188219'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Existing scans all predate this gate -- server_default backfills
    # them as NOT reviewed (false), the honest state: none of them were
    # ever actually looked at under this new, stricter meaning.
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('human_reviewed', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.drop_column('human_reviewed')
