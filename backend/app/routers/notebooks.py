from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.db import get_db
from app.models import Notebook, Page
from app.schemas import NotebookLayoutUpdate, NotebookOut
from app.services.naming import natural_sort_key

router = APIRouter(prefix="/projects/{project_id}/notebooks", tags=["notebooks"])


@router.get("", response_model=list[NotebookOut])
def list_notebooks(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    # By number, "Journal 2" before "Journal 10" (audit #43); unordered before.
    notebooks = sorted(db.query(Notebook).filter_by(project_id=project_id), key=lambda nb: natural_sort_key(nb.label))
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
