"""transcription retry tracking (page attempts/error, batch poll_failures/error)

Revision ID: c1d8e5f6a7b2
Revises: b7e4a1f2c9d3
Create Date: 2026-11-29 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c1d8e5f6a7b2'
down_revision: Union[str, None] = 'b7e4a1f2c9d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('transcription_attempts', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('last_transcription_error', sa.String(), nullable=True))
    with op.batch_alter_table('batches', schema=None) as batch_op:
        batch_op.add_column(sa.Column('poll_failures', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('error', sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('batches', schema=None) as batch_op:
        batch_op.drop_column('error')
        batch_op.drop_column('poll_failures')
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.drop_column('last_transcription_error')
        batch_op.drop_column('transcription_attempts')
