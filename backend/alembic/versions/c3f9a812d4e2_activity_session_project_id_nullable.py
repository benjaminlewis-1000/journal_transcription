"""activity_sessions.project_id nullable (admin-task time tracking)

Revision ID: c3f9a812d4e2
Revises: b28e71c93a01
Create Date: 2026-11-23 15:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3f9a812d4e2"
down_revision: Union[str, None] = "b28e71c93a01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # SQLite can't ALTER COLUMN directly; batch mode recreates the table.
    with op.batch_alter_table("activity_sessions") as batch_op:
        batch_op.alter_column("project_id", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("activity_sessions") as batch_op:
        batch_op.alter_column("project_id", existing_type=sa.String(), nullable=False)
