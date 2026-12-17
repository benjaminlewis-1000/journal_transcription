"""bundle OCR words into one list per OCR run (audit 2026-12-15 #15)

Revision ID: f4a6c8e0b2d1
Revises: e1f3a5b7c9d2
Create Date: 2026-12-17 00:00:00.000000

Moves every ocr_words row into its run's new ocr_runs.words list, in the
order the app has always read them (rowid order -- the old relationship
had no ORDER BY, so a page's words came back in insertion order), then
drops ocr_words. Entry shape: see app.services.ocr_align.pack_word,
duplicated here on purpose so this migration never changes if that does.
"""
import json
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'f4a6c8e0b2d1'
down_revision: Union[str, None] = 'e1f3a5b7c9d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _pack(text, conf, para, bbox_json) -> dict:
    bbox = json.loads(bbox_json) if bbox_json else {}
    return {
        "word": text,
        "box": [n for v in (bbox or {}).get("vertices", []) for n in (v["x"], v["y"])],
        "conf": None if conf is None else round(conf, 3),
        "para": para,
    }


def upgrade() -> None:
    op.add_column('ocr_runs', sa.Column('words', sa.JSON(), nullable=True))
    conn = op.get_bind()

    expected = conn.execute(sa.text("SELECT count(*) FROM ocr_words")).scalar()
    bundles: dict[str, list] = {}
    rows = conn.execute(sa.text("SELECT ocr_run_id, text, confidence, line, bbox FROM ocr_words ORDER BY rowid"))
    for run_id, text, conf, para, bbox_json in rows:
        bundles.setdefault(run_id, []).append(_pack(text, conf, para, bbox_json))

    update = sa.text("UPDATE ocr_runs SET words = :words WHERE id = :id")
    for run_id, words in bundles.items():
        conn.execute(update, {"id": run_id, "words": json.dumps(words)})
    conn.execute(sa.text("UPDATE ocr_runs SET words = '[]' WHERE words IS NULL"))

    moved = sum(
        len(json.loads(w)) for (w,) in conn.execute(sa.text("SELECT words FROM ocr_runs"))
    )
    if moved != expected:
        raise RuntimeError(f"OCR word bundling moved {moved} words, expected {expected} -- nothing dropped")

    op.drop_table('ocr_words')


def downgrade() -> None:
    op.create_table(
        'ocr_words',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('ocr_run_id', sa.String(), nullable=False),
        sa.Column('line', sa.Integer(), nullable=False),
        sa.Column('text', sa.String(), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=True),
        sa.Column('bbox', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(['ocr_run_id'], ['ocr_runs.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    conn = op.get_bind()
    insert = sa.text(
        "INSERT INTO ocr_words (id, ocr_run_id, line, text, confidence, bbox) "
        "VALUES (:id, :run, :line, :text, :conf, :bbox)"
    )
    for run_id, words_json in conn.execute(sa.text("SELECT id, words FROM ocr_runs ORDER BY rowid")).fetchall():
        for w in json.loads(words_json or "[]"):
            box = w["box"]
            bbox = {"vertices": [{"x": box[i], "y": box[i + 1]} for i in range(0, len(box), 2)]} if box else {}
            conn.execute(insert, {
                "id": str(uuid.uuid4()), "run": run_id, "line": w["para"], "text": w["word"],
                "conf": w["conf"], "bbox": json.dumps(bbox),
            })
    with op.batch_alter_table('ocr_runs', schema=None) as batch_op:
        batch_op.drop_column('words')
