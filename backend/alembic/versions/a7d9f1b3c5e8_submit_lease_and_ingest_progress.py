"""projects: submit lease, interrupted-submit and submit-error notes;
ingest_runs.last_progress_at (audit #26: no double submits, nothing hangs
silently)

Revision ID: a7d9f1b3c5e8
Revises: f6c8e0a2b4d7
Create Date: 2026-12-22 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a7d9f1b3c5e8'
down_revision: Union[str, None] = 'f6c8e0a2b4d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.add_column(sa.Column('submit_lease_until', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('submit_lease_token', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('submit_interrupted_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('last_submit_error', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('last_submit_error_at', sa.DateTime(), nullable=True))
    with op.batch_alter_table('ingest_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('last_progress_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('ingest_runs', schema=None) as batch_op:
        batch_op.drop_column('last_progress_at')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_column('last_submit_error_at')
        batch_op.drop_column('last_submit_error')
        batch_op.drop_column('submit_interrupted_at')
        batch_op.drop_column('submit_lease_token')
        batch_op.drop_column('submit_lease_until')
