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
from app.services.dates import reflow_inferred_dates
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
    return db.query(Entry).filter_by(notebook_id=notebook_id).order_by(Entry.date).all()


@router.put("/entries/{entry_id}/date")
def set_manual_date(project_id: str, entry_id: str, date: str, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    entry = db.get(Entry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404)
    entry.date = date
    entry.date_source = "manual"
    db.commit()
    reflow_inferred_dates(db, entry.notebook_id)
    return {"ok": True}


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
