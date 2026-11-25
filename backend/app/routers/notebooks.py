from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.db import get_db
from app.models import Notebook, Page, Scan
from app.schemas import NotebookLayoutUpdate, NotebookOut

router = APIRouter(prefix="/projects/{project_id}/notebooks", tags=["notebooks"])


@router.get("", response_model=list[NotebookOut])
def list_notebooks(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    return db.query(Notebook).filter_by(project_id=project_id).all()


@router.patch("/{notebook_id}/layout")
def set_layout(project_id: str, notebook_id: str, body: NotebookLayoutUpdate, current: CurrentUser = Depends(require_project_role("owner")), db: Session = Depends(get_db)):
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    notebook.layout = body.layout
    db.commit()
    return {"ok": True}


@router.get("/{notebook_id}/split-queue")
def split_queue(project_id: str, notebook_id: str, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Everything still needing a human look before its pages can ever
    be submitted for real transcription (see Scan.human_reviewed) --
    spread scans with a split line to confirm, worst score first, *and*
    single-page scans that were auto-turned into a Page with zero human
    involvement (a rotated page, or a spread the algorithm missed, can
    hide in there just as easily as a bad split can).
    """
    spreads = (
        db.query(Scan)
        .filter_by(notebook_id=notebook_id, is_spread=True, split_status="pending")
        .order_by(Scan.split_score.asc())
        .all()
    )
    singles = (
        db.query(Scan)
        .filter_by(notebook_id=notebook_id, is_spread=False, human_reviewed=False)
        .filter(Scan.split_score.isnot(None))
        .order_by(Scan.discovered_at.asc())
        .all()
    )
    return [
        {
            "scan_id": s.id,
            "filename": s.filename,
            "kind": "spread",
            "split_x": s.split_x,
            "split_x_bottom": s.split_x_bottom,
            "score": s.split_score,
            "width": s.width,
            "rotation": s.rotation,
        }
        for s in spreads
    ] + [
        {
            "scan_id": s.id,
            "filename": s.filename,
            "kind": "single",
            "split_x": None,
            "split_x_bottom": None,
            "score": s.split_score,
            "width": s.width,
            "rotation": s.rotation,
        }
        for s in singles
    ]


@router.post("/{notebook_id}/reorder")
def reorder_pages(project_id: str, notebook_id: str, page_ids_in_order: list[str], current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Manual drag-to-fix reordering. This and ingest are the only writers
    of `pages.seq`.

    Two-phase update: `(notebook_id, seq)` is unique, so writing final seq
    values directly can collide mid-transaction with another page's
    not-yet-updated old value (e.g. reversing [0,1,2] tries to set a page to
    seq=0 while the page that currently holds seq=0 hasn't moved yet).
    Negative placeholders first, which can never collide with an existing
    non-negative seq, sidesteps that.
    """
    pages = []
    for page_id in page_ids_in_order:
        page = db.get(Page, page_id)
        if page is None or page.notebook_id != notebook_id:
            raise HTTPException(status_code=400, detail=f"page {page_id} not in this notebook")
        pages.append(page)

    for placeholder, page in enumerate(pages):
        page.seq = -(placeholder + 1)
    db.flush()
    for seq, page in enumerate(pages):
        page.seq = seq
    db.commit()
    return {"ok": True}
