"""add span kind column

Revision ID: 46e8b1329a87
Revises: 5e587f1dbc06
Create Date: 2026-11-24 07:04:00.762593

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '46e8b1329a87'
down_revision: Union[str, None] = '5e587f1dbc06'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Existing rows all predate "kind" (it's a new uncertain/awkward
    # distinction) -- server_default backfills them as "uncertain",
    # the kind every one of them actually is.
    with op.batch_alter_table('spans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(), nullable=False, server_default='uncertain'))


def downgrade() -> None:
    with op.batch_alter_table('spans', schema=None) as batch_op:
        batch_op.drop_column('kind')
