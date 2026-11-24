"""The model/settings benchmark is just a report over the `runs` table —
every transcription attempt, including benchmark ones, is a normal `runs`
row, so no separate storage is needed. Run the benchmark by submitting the
same test pages through multiple engines/models (via transcribe.py) and
then calling `compare_runs` here against hand-checked reference text.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import Run


@dataclass
class BenchmarkRow:
    run_id: str
    model: str
    engine: str
    word_error_rate: float
    flagged_recall: float  # share of real errors that were flagged as uncertain
    tokens_in: int | None
    tokens_out: int | None
    cost: float | None


def word_error_rate(hypothesis: str, reference: str) -> float:
    hyp_words = hypothesis.split()
    ref_words = reference.split()
    if not ref_words:
        return 0.0
    matcher = difflib.SequenceMatcher(None, ref_words, hyp_words)
    matches = sum(block.size for block in matcher.get_matching_blocks())
    errors = len(ref_words) - matches
    return round(max(errors, 0) / len(ref_words), 4)


def flagged_recall(hypothesis_text: str, reference_text: str, flagged_spans: list[str]) -> float:
    """Of the words that actually differ from the reference, what fraction
    were in the model's own `uncertain` list? Crude word-level diff, good
    enough for comparing engines/models against each other.
    """
    hyp_words = hypothesis_text.split()
    ref_words = reference_text.split()
    matcher = difflib.SequenceMatcher(None, ref_words, hyp_words)
    wrong_words = set()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            wrong_words.update(hyp_words[j1:j2])
    if not wrong_words:
        return 1.0
    flagged_lower = {w.lower() for s in flagged_spans for w in s.split()}
    caught = sum(1 for w in wrong_words if w.lower() in flagged_lower)
    return round(caught / len(wrong_words), 4)


def compare_runs(db: Session, run_ids: list[str], references: dict[str, str]) -> list[BenchmarkRow]:
    """`references` maps page_id -> hand-checked transcription text."""
    rows = []
    for run_id in run_ids:
        run = db.get(Run, run_id)
        if run is None:
            continue
        reference = references.get(run.page_id)
        if reference is None:
            continue
        hypothesis = "\n".join(line["text"] for line in run.raw_json.get("lines", []))
        flagged = [u["text"] for u in run.raw_json.get("uncertain", [])]
        rows.append(
            BenchmarkRow(
                run_id=run.id,
                model=run.model,
                engine=run.engine,
                word_error_rate=word_error_rate(hypothesis, reference),
                flagged_recall=flagged_recall(hypothesis, reference, flagged),
                tokens_in=run.tokens_in,
                tokens_out=run.tokens_out,
                cost=run.cost,
            )
        )
    return rows
