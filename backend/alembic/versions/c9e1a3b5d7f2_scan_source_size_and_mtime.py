"""scans.source_size and scans.source_mtime_ns: local-folder ingest reads a
file again only when either has changed (audit #16)

Revision ID: c9e1a3b5d7f2
Revises: a7d9f1b3c5e8
Create Date: 2026-12-22 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c9e1a3b5d7f2'
down_revision: Union[str, None] = 'a7d9f1b3c5e8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Left empty: each local scan's are noted by its first ingest after
    # this, which reads the file once to check it against file_hash.
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('source_size', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('source_mtime_ns', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('scans', schema=None) as batch_op:
        batch_op.drop_column('source_mtime_ns')
        batch_op.drop_column('source_size')
