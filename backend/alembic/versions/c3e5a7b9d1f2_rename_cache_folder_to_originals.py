"""rename the Drive originals folder from cache/ to originals/

Revision ID: c3e5a7b9d1f2
Revises: b8d0f2a4c6e1
Create Date: 2026-12-17 18:00:00.000000

Since page pictures stopped being saved (b8d0f2a4c6e1), the downloaded
originals are the only copy of the pixels the app has, so "cache" was a
dangerous name for them. Moves <data dir>/cache to <data dir>/originals
and rewrites every scans.source_ref under it to match. Local-folder scans
(read in place, elsewhere) aren't touched.

Refuses to run if both folders exist, rather than guessing which to keep.
"""
from pathlib import Path
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'c3e5a7b9d1f2'
down_revision: Union[str, None] = 'b8d0f2a4c6e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _move(old_name: str, new_name: str) -> None:
    from app.config import get_settings

    data_dir = Path(get_settings().journal_data_dir)
    old_dir, new_dir = data_dir / old_name, data_dir / new_name
    old_prefix, new_prefix = f"{old_dir}/", f"{new_dir}/"

    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, source_ref FROM scans WHERE substr(source_ref, 1, :n) = :prefix"),
        {"n": len(old_prefix), "prefix": old_prefix},
    ).fetchall()

    if old_dir.exists() and new_dir.exists():
        raise RuntimeError(f"both {old_dir} and {new_dir} exist -- merge them by hand first")
    if rows and not old_dir.exists() and not new_dir.exists():
        raise RuntimeError(f"{len(rows)} scans point under {old_dir}, which doesn't exist")

    for scan_id, source_ref in rows:
        conn.execute(
            sa.text("UPDATE scans SET source_ref = :ref WHERE id = :id"),
            {"ref": new_prefix + source_ref[len(old_prefix):], "id": scan_id},
        )
    if old_dir.exists():
        old_dir.rename(new_dir)


def upgrade() -> None:
    _move("cache", "originals")


def downgrade() -> None:
    _move("originals", "cache")
