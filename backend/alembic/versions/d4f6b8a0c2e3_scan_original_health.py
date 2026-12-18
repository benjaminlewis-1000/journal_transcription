"""track each scan's original: missing, changed, last checked

Revision ID: d4f6b8a0c2e3
Revises: c3e5a7b9d1f2
Create Date: 2026-12-18 12:00:00.000000

Written by the worker's originals check (app/services/originals_check.py).
All four start empty: the first check fills them in.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'd4f6b8a0c2e3'
down_revision: Union[str, None] = 'c3e5a7b9d1f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("scans") as batch:
        batch.add_column(sa.Column("original_problem", sa.String(), nullable=True))
        batch.add_column(sa.Column("original_problem_note", sa.Text(), nullable=True))
        batch.add_column(sa.Column("original_checked_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("original_repair_tried_at", sa.DateTime(), nullable=True))
    op.create_index("ix_scans_original_problem", "scans", ["original_problem"])


def downgrade() -> None:
    op.drop_index("ix_scans_original_problem", table_name="scans")
    with op.batch_alter_table("scans") as batch:
        batch.drop_column("original_repair_tried_at")
        batch.drop_column("original_checked_at")
        batch.drop_column("original_problem_note")
        batch.drop_column("original_problem")
