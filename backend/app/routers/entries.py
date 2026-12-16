from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.config import get_settings
from app.db import get_db
from app.models import Entry, Notebook
from app.schemas import EntryOut
from app.services import export as export_service
from app.services.notebook_pages import pages_with_seq_for_notebook
from app.services.pages_review import assemble_paragraph_text, effective_lines, segment_lines
from app.services.stitch import stitch_notebook

router = APIRouter(prefix="/projects/{project_id}", tags=["entries"])


@router.post("/notebooks/{notebook_id}/stitch")
def stitch(project_id: str, notebook_id: str, dry_run: bool = False, current: CurrentUser = Depends(require_project_role("owner")), db: Session = Depends(get_db)):
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    entries = stitch_notebook(db, notebook, dry_run=dry_run)
    return {"entries": len(entries), "dry_run": dry_run}


@router.get("/notebooks/{notebook_id}/entries", response_model=list[EntryOut])
def list_entries(project_id: str, notebook_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """Ordered by each entry's own lowest page `seq`, not by date -- an
    undated entry (no marker of its own to infer a date from) would
    otherwise sort to the very end (`ORDER BY date` puts NULLs last),
    yanking it out of the notebook's actual reading order. Page `seq`
    always reflects genuine physical order, so anchoring every entry
    (dated or not) to its own first page keeps an undated aside exactly
    where it was written -- right before whatever dated entry comes
    next -- instead of dumped at the bottom regardless of when it
    actually happened.
    """
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    entries = db.query(Entry).filter_by(notebook_id=notebook_id).all()
    # Includes pages pointed in from another project, not just this
    # notebook's own primary ones -- see pages_with_seq_for_notebook.
    pages_with_seq = pages_with_seq_for_notebook(db, notebook_id)
    pages_by_id = {page.id: page for page, _ in pages_with_seq}
    seq_by_id = {page.id: seq for page, seq in pages_with_seq}

    def anchor_seq(entry: Entry) -> float:
        seqs = [seq_by_id[ep.page_id] for ep in entry.entry_pages if ep.page_id in seq_by_id]
        return min(seqs) if seqs else float("inf")

    entries.sort(key=anchor_seq)

    out = []
    for entry in entries:
        segments = []
        for ep in sorted(entry.entry_pages, key=lambda ep: ep.order):
            page = pages_by_id.get(ep.page_id)
            if page is None:
                continue
            seg_lines = segment_lines(effective_lines(page), ep.start_line, ep.end_line)
            segments.append(
                {
                    "page_id": page.id,
                    "page_seq": seq_by_id.get(page.id),
                    "start_line": ep.start_line,
                    "end_line": ep.end_line,
                    "text": assemble_paragraph_text(seg_lines),
                    "text_version": page.text.version if page.text else None,
                }
            )
        out.append(
            {
                "id": entry.id,
                "date": entry.date,
                "date_source": entry.date_source,
                "text": entry.text,
                "page_breaks": entry.page_breaks,
                "segments": segments,
            }
        )
    return out




@router.post("/notebooks/{notebook_id}/export")
def export_notebook(
    project_id: str,
    notebook_id: str,
    format: str,
    edition: str = "text",
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)

    settings = get_settings()
    out_dir = Path(settings.journal_data_dir) / "exports" / project_id
    out_dir.mkdir(parents=True, exist_ok=True)

    if format == "md":
        path = export_service.export_markdown(db, notebook, out_dir / f"{notebook.label}.md")
    elif format == "epub":
        path = export_service.export_epub(db, notebook, out_dir / f"{notebook.label}.epub", edition=edition)
    elif format == "html":
        path = export_service.export_html(db, notebook, out_dir / f"{notebook.label}.html")
    elif format == "pdf":
        path = export_service.export_pdf(db, notebook, out_dir / f"{notebook.label}.pdf")
    else:
        raise HTTPException(status_code=400, detail=f"unknown format {format}")

    return FileResponse(path)
