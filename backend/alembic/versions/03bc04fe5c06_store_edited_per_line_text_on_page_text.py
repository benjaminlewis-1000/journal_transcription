"""store edited per-line text on page_text

Revision ID: 03bc04fe5c06
Revises: a3f976250778
Create Date: 2026-11-26 14:05:42.890798

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '03bc04fe5c06'
down_revision: Union[str, None] = 'a3f976250778'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Autogenerate also proposed a real FK constraint on
    # projects.credential_owner_id -- pre-existing drift unrelated to this
    # change (that column predates this migration, see a3f976250778's own
    # note), left alone here rather than folded into an unrelated column add.
    with op.batch_alter_table('page_text', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lines_json', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('page_text', schema=None) as batch_op:
        batch_op.drop_column('lines_json')
