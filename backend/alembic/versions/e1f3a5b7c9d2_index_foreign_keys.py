"""index the foreign keys looked up per page (audit 2026-12-15 #15)

Revision ID: e1f3a5b7c9d2
Revises: d7e9f1a3b5c6
Create Date: 2026-12-17 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'e1f3a5b7c9d2'
down_revision: Union[str, None] = 'd7e9f1a3b5c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, column) -- each looked up by that column alone, often once per
# page in a loop (stitching, the entry list, export). notebook_pages and
# entry_pages are keyed (notebook_id/entry_id, page_id), which only covers
# lookups by the *first* column, so page_id needs its own index there too.
INDEXES = [
    ("runs", "page_id"),
    ("spans", "run_id"),
    ("ocr_runs", "page_id"),
    ("pages", "scan_id"),
    ("entry_pages", "page_id"),
    ("notebook_pages", "page_id"),
]


def upgrade() -> None:
    for table, column in INDEXES:
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table, column in INDEXES:
        op.drop_index(f"ix_{table}_{column}", table_name=table)
