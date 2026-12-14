"""add notebook_pages for cross-project page sharing

Revision ID: b3c5d7e9f1a2
Revises: a1b2c3d4e5f6
Create Date: 2026-12-14 21:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3c5d7e9f1a2'
down_revision: Union[str, None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'notebook_pages',
        sa.Column('notebook_id', sa.String(), sa.ForeignKey('notebooks.id'), primary_key=True),
        sa.Column('page_id', sa.String(), sa.ForeignKey('pages.id'), primary_key=True),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.UniqueConstraint('notebook_id', 'seq', name='uq_notebook_page_pointer_seq'),
    )


def downgrade() -> None:
    op.drop_table('notebook_pages')
