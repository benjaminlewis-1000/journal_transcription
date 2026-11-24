from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.db import get_db
from app.models import Mention, Person
from app.schemas import PersonIn

router = APIRouter(prefix="/projects/{project_id}/people", tags=["people"])


@router.get("")
def list_people(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    people = db.query(Person).filter_by(project_id=project_id).all()
    return [
        {"id": p.id, "canonical_name": p.canonical_name, "role": p.role, "mentions": len(p.mentions)}
        for p in people
    ]


@router.post("")
def create_person(project_id: str, body: PersonIn, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    person = Person(project_id=project_id, **body.model_dump())
    db.add(person)
    db.commit()
    return {"id": person.id}


@router.post("/{person_id}/merge/{other_person_id}")
def merge_people(project_id: str, person_id: str, other_person_id: str, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Folds `other_person_id`'s mentions into `person_id` (a name-variant
    merge, e.g. "Danni" into "Dani") and deletes the now-empty duplicate.
    """
    keep = db.get(Person, person_id)
    drop = db.get(Person, other_person_id)
    if keep is None or drop is None or keep.project_id != project_id or drop.project_id != project_id:
        raise HTTPException(status_code=404)

    db.query(Mention).filter_by(person_id=drop.id).update({"person_id": keep.id})
    db.delete(drop)
    db.commit()
    return {"ok": True}
