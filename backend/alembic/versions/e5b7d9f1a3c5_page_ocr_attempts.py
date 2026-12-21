"""pages.ocr_attempts and last_ocr_error: Vision OCR gives up on a page
after 3 failed tries instead of retrying it every minute (audit #10)

Revision ID: e5b7d9f1a3c5
Revises: d4f6b8a0c2e3
Create Date: 2026-12-20 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e5b7d9f1a3c5'
down_revision: Union[str, None] = 'd4f6b8a0c2e3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('ocr_attempts', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('last_ocr_error', sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.drop_column('last_ocr_error')
        batch_op.drop_column('ocr_attempts')
