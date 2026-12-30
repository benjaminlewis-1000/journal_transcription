"""review_positions: each reviewer's last reviewed page in a project, so the
review screen carries on after it and keeps people apart

Revision ID: e8b0c2d4f6a9
Revises: d2f4a6c8e0b3
Create Date: 2026-12-30 18:00:00.000000

A new table only: nothing existing is rebuilt, and it starts empty (there's
no record of who reviewed what when, so everyone starts as if new: at the
first free page, or away from anyone else reviewing).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e8b0c2d4f6a9'
down_revision: Union[str, None] = 'd2f4a6c8e0b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'review_positions',
        sa.Column('project_id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('page_id', sa.String(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['page_id'], ['pages.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id']),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('project_id', 'user_id'),
    )


def downgrade() -> None:
    op.drop_table('review_positions')
