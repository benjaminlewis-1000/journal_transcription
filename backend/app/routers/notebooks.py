from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.db import get_db
from app.models import Notebook, Page
from app.schemas import NotebookLayoutUpdate, NotebookOut

router = APIRouter(prefix="/projects/{project_id}/notebooks", tags=["notebooks"])


@router.get("", response_model=list[NotebookOut])
def list_notebooks(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    notebooks = db.query(Notebook).filter_by(project_id=project_id).all()
    reviewed_notebook_ids = {
        row[0]
        for row in db.query(Page.notebook_id)
        .filter(Page.notebook_id.in_([nb.id for nb in notebooks]), Page.status == "reviewed")
        .distinct()
        .all()
    }
    return [
        NotebookOut(id=nb.id, label=nb.label, layout=nb.layout, has_reviewed_pages=nb.id in reviewed_notebook_ids)
        for nb in notebooks
    ]


@router.patch("/{notebook_id}/layout")
def set_layout(project_id: str, notebook_id: str, body: NotebookLayoutUpdate, current: CurrentUser = Depends(require_project_role("owner")), db: Session = Depends(get_db)):
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    notebook.layout = body.layout
    db.commit()
    return {"ok": True}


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
    # The per-page check below only proves each page is in `notebook_id`
    # -- not that `notebook_id` is in this route's project, which is all
    # require_project_role vouched for (audit 2026-12-15 #6).
    notebook = db.get(Notebook, notebook_id)
    if notebook is None or notebook.project_id != project_id:
        raise HTTPException(status_code=404)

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
