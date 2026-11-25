"""add scan split_x_bottom

Revision ID: d0562f7b5542
Revises: 31d7a6602135
Create Date: 2026-11-24 19:36:07.990157

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd0562f7b5542'
down_revision: Union[str, None] = '31d7a6602135'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('split_x_bottom', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.drop_column('split_x_bottom')
