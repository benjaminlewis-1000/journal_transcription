"""cache line anchors and span bbox_approx

Revision ID: a3f976250778
Revises: d0562f7b5542
Create Date: 2026-11-26 03:02:55.462697

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a3f976250778'
down_revision: Union[str, None] = 'd0562f7b5542'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Autogenerate also proposed adding a real FK constraint on
    # projects.credential_owner_id -- pre-existing drift unrelated to
    # this change (that column predates this migration), left alone
    # here rather than folded into an unrelated cache-columns migration.
    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('line_anchors', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('cached_ocr_run_id', sa.String(), nullable=True))

    with op.batch_alter_table('spans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('bbox_approx', sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('spans', schema=None) as batch_op:
        batch_op.drop_column('bbox_approx')

    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.drop_column('cached_ocr_run_id')
        batch_op.drop_column('line_anchors')
