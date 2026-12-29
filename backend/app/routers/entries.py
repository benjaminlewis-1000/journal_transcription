from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.config import get_settings
from app.db import get_db
from app.models import Notebook
from app.schemas import EntryOut
from app.services import export as export_service
from app.services.entry_order import notebook_entries
from app.services.pages_review import assemble_paragraph_text, effective_lines, segment_lines
from app.services.stitch import stitch_notebook

router = APIRouter(prefix="/projects/{project_id}", tags=["entries"])


@router.post("/notebooks/{notebook_id}/stitch")
def stitch(project_id: str, notebook_id: str, dry_run: bool = False, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Rebuilds the notebook's entries from its reviewed pages. Editors may
    (audit #33): their review saves re-stitch anyway, and the reading
    screen asks for it after a picture box changes."""
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    entries = stitch_notebook(db, notebook, dry_run=dry_run)
    return {"entries": len(entries), "dry_run": dry_run}


@router.get("/notebooks/{notebook_id}/entries", response_model=list[EntryOut])
def list_entries(project_id: str, notebook_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """In reading order, the same order every export uses
    (`entry_order.notebook_entries`)."""
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    ordered = notebook_entries(db, notebook_id)
    pages_by_id, seq_by_id = ordered.pages_by_id, ordered.seq_by_id

    out = []
    for item in ordered.entries:
        entry = item.entry
        segments = []
        for ep in item.entry_pages:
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
                "pictures": entry.pictures or [],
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
    elif format in ("html", "pdf"):
        export = export_service.export_html if format == "html" else export_service.export_pdf
        try:
            path = export(db, notebook, out_dir / f"{notebook.label}.{format}")
        except NotImplementedError as exc:  # placeholders for now: a clear answer, not a 500
            raise HTTPException(status_code=501, detail=str(exc))
    else:
        raise HTTPException(status_code=400, detail=f"unknown format {format}")

    return FileResponse(path)
