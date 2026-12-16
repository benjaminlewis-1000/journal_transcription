"""per-window review lease (pages.lease_window) and page_text.version

Revision ID: d7e9f1a3b5c6
Revises: c4d6e8f0a2b4
Create Date: 2026-12-16 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7e9f1a3b5c6'
down_revision: Union[str, None] = 'c4d6e8f0a2b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Plain ADD COLUMNs (no batch table rebuild): both nullable.
    op.add_column('pages', sa.Column('lease_window', sa.String(), nullable=True))
    op.add_column('page_text', sa.Column('version', sa.String(), nullable=True))
    # Every existing row gets its own random starting version.
    op.execute("UPDATE page_text SET version = lower(hex(randomblob(16))) WHERE version IS NULL")


def downgrade() -> None:
    with op.batch_alter_table('page_text', schema=None) as batch_op:
        batch_op.drop_column('version')
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.drop_column('lease_window')
