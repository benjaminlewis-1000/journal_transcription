"""save each page's cut area instead of a cut-out picture

Revision ID: b8d0f2a4c6e1
Revises: f4a6c8e0b2d1
Create Date: 2026-12-17 12:00:00.000000

Adds pages.crop -- where the page sits on its scan's original, see
app.services.page_image.PageCrop -- and drops pages.image_path: a page's
picture is now cut from the original whenever it's needed, from crop.

Each existing page's crop is worked out exactly the way its saved picture
was cut: the scan's rotation, and for a spread half the scan's split_x /
split_x_bottom with 20 px of binding trimmed off each side of the cut (the
GUTTER_STRIP_WIDTH // 2 those pictures were made with). Duplicated here on
purpose, so this migration never changes if the app's split code does.
Checked against the live pictures on 2026-12-17: all 1,635 re-cut this
way came out the same size and position.

The saved pictures under <data dir>/pages are left on disk; delete them
by hand once satisfied. Downgrading re-cuts them from the originals.
"""
import json
import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from PIL import Image


revision: str = 'b8d0f2a4c6e1'
down_revision: Union[str, None] = 'f4a6c8e0b2d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TRIM = 20


def _original_path(source_ref: str) -> str:
    """Where the original is now. A database from before c3e5a7b9d1f2
    (restored from a backup, say) still names Drive originals under
    <data dir>/cache/, but the files themselves moved to
    <data dir>/originals/ when that migration ran on the live install --
    so look there when the old path is gone. c3e5a7b9d1f2, which runs
    right after this one, rewrites the paths themselves."""
    if os.path.exists(source_ref):
        return source_ref
    from app.config import get_settings

    data_dir = get_settings().journal_data_dir.rstrip("/")
    old_prefix = f"{data_dir}/cache/"
    if source_ref.startswith(old_prefix):
        moved = f"{data_dir}/originals/{source_ref[len(old_prefix):]}"
        if os.path.exists(moved):
            return moved
    return source_ref  # let Image.open report it


def _crop(side, source_ref, rotation, split_x, split_x_bottom) -> dict:
    with Image.open(_original_path(source_ref)) as original:
        width, height = original.size
    turned_width = height if rotation % 180 == 90 else width
    if side == "single":
        return {"rotation": rotation, "left": [0, 0], "right": [turned_width, turned_width]}
    if split_x is None:
        raise RuntimeError(f"a {side} page's scan has no split_x: {source_ref}")
    bottom = split_x if split_x_bottom is None else split_x_bottom
    if side == "L":
        return {"rotation": rotation, "left": [0, 0], "right": [split_x - TRIM, bottom - TRIM]}
    if side == "R":
        return {"rotation": rotation, "left": [split_x + TRIM, bottom + TRIM], "right": [turned_width, turned_width]}
    raise RuntimeError(f"unknown page side {side!r}")


def upgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('crop', sa.JSON(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT p.id, p.side, s.source_ref, s.rotation, s.split_x, s.split_x_bottom "
        "FROM pages p JOIN scans s ON s.id = p.scan_id"
    )).fetchall()
    for page_id, side, source_ref, rotation, split_x, split_x_bottom in rows:
        crop = _crop(side or "single", source_ref, (rotation or 0) % 360, split_x, split_x_bottom)
        conn.execute(sa.text("UPDATE pages SET crop = :crop WHERE id = :id"), {"crop": json.dumps(crop), "id": page_id})

    missing = conn.execute(sa.text("SELECT COUNT(*) FROM pages WHERE crop IS NULL")).scalar()
    if missing:
        raise RuntimeError(f"{missing} pages got no crop")

    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.alter_column('crop', existing_type=sa.JSON(), nullable=False)
        batch_op.drop_column('image_path')


def downgrade() -> None:
    """Re-cuts every page's picture into <data dir>/pages/<notebook>/,
    named the way they used to be, and points image_path at it."""
    from pathlib import Path

    from app.config import get_settings
    from app.services.page_image import PageCrop, render

    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('image_path', sa.String(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT p.id, p.notebook_id, p.scan_id, p.side, p.crop, s.source_ref FROM pages p JOIN scans s ON s.id = p.scan_id"
    )).fetchall()
    pages_dir = Path(get_settings().journal_data_dir) / "pages"
    for page_id, notebook_id, scan_id, side, crop, source_ref in rows:
        out_dir = pages_dir / notebook_id
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{scan_id}_{side or 'single'}.jpg"
        crop = json.loads(crop) if isinstance(crop, str) else crop
        render(source_ref, PageCrop.from_json(crop)).convert("RGB").save(path, "JPEG", quality=90)
        conn.execute(sa.text("UPDATE pages SET image_path = :path WHERE id = :id"), {"path": str(path), "id": page_id})

    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.alter_column('image_path', existing_type=sa.String(), nullable=False)
        batch_op.drop_column('crop')
