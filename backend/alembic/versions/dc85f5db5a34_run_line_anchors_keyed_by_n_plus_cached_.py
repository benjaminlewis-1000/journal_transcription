"""run line_anchors keyed by n, plus cached_inserted_lines

Revision ID: dc85f5db5a34
Revises: 51e371b058bd
Create Date: 2026-11-28 15:36:50.314186

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dc85f5db5a34'
down_revision: Union[str, None] = '51e371b058bd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Only this column is actually ours -- autogenerate also proposed
    # re-adding projects.credential_owner_id's FK constraint, a pre-
    # existing SQLite autogenerate false-positive (SQLite's reflection
    # of batch-table-recreated FKs confuses alembic's comparer), not a
    # real schema change here.
    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('cached_inserted_lines', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.drop_column('cached_inserted_lines')
