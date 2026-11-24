"""Permanently deletes a project and everything under it. SQLite has
foreign keys enforced (`PRAGMA foreign_keys=ON`, see app/db.py), so this
has to delete bottom-up through the dependency graph rather than relying
on ORM cascade config across a dozen models -- one explicit, auditable
order is easier to get right than scattered `cascade="all,
delete-orphan"` settings.

This is the real, irreversible delete -- `archive_project` (routers/
projects.py) is the soft, reversible one. The frontend's type-the-
project-name confirmation is the only thing standing between a click and
this running.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import (
    ActivitySession,
    Batch,
    Entry,
    EntryPage,
    IngestRun,
    Mention,
    Notebook,
    OcrRun,
    OcrWord,
    Page,
    PageText,
    Person,
    Project,
    ProjectMember,
    Run,
    Scan,
    Span,
)


def delete_project(db: Session, project: Project) -> None:
    notebook_ids = [n.id for n in db.query(Notebook.id).filter_by(project_id=project.id).all()]
    page_ids = [p.id for p in db.query(Page.id).filter(Page.notebook_id.in_(notebook_ids)).all()]
    run_ids = [r.id for r in db.query(Run.id).filter(Run.page_id.in_(page_ids)).all()]
    ocr_run_ids = [o.id for o in db.query(OcrRun.id).filter(OcrRun.page_id.in_(page_ids)).all()]
    entry_ids = [e.id for e in db.query(Entry.id).filter(Entry.notebook_id.in_(notebook_ids)).all()]
    person_ids = [p.id for p in db.query(Person.id).filter_by(project_id=project.id).all()]

    db.query(Mention).filter(Mention.person_id.in_(person_ids)).delete(synchronize_session=False)
    db.query(Span).filter(Span.run_id.in_(run_ids)).delete(synchronize_session=False)
    db.query(PageText).filter(PageText.page_id.in_(page_ids)).delete(synchronize_session=False)
    db.query(OcrWord).filter(OcrWord.ocr_run_id.in_(ocr_run_ids)).delete(synchronize_session=False)
    db.query(OcrRun).filter(OcrRun.id.in_(ocr_run_ids)).delete(synchronize_session=False)
    db.query(Run).filter(Run.id.in_(run_ids)).delete(synchronize_session=False)
    db.query(EntryPage).filter(EntryPage.entry_id.in_(entry_ids)).delete(synchronize_session=False)
    db.query(Entry).filter(Entry.id.in_(entry_ids)).delete(synchronize_session=False)
    db.query(Page).filter(Page.id.in_(page_ids)).delete(synchronize_session=False)
    db.query(Scan).filter(Scan.notebook_id.in_(notebook_ids)).delete(synchronize_session=False)
    db.query(Person).filter(Person.id.in_(person_ids)).delete(synchronize_session=False)
    db.query(Batch).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(Notebook).filter(Notebook.id.in_(notebook_ids)).delete(synchronize_session=False)
    db.query(ProjectMember).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(ActivitySession).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(IngestRun).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.delete(project)
