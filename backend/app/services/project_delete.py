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

import os
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import (
    ActivitySession,
    Batch,
    Entry,
    EntryPage,
    IngestRun,
    Mention,
    Notebook,
    NotebookPage,
    OcrRun,
    Page,
    PagePicture,
    PageText,
    Person,
    Project,
    ProjectMember,
    Run,
    Scan,
    Span,
)
from app.services.ingest import originals_folder


def delete_project(db: Session, project: Project) -> None:
    notebook_ids = [n.id for n in db.query(Notebook.id).filter_by(project_id=project.id).all()]
    page_ids = [p.id for p in db.query(Page.id).filter(Page.notebook_id.in_(notebook_ids)).all()]

    # A page this project primarily owns can be pointed into by a
    # DIFFERENT, still-alive project (see app/services/notebook_pages.py)
    # -- deleting it outright would destroy that other project's content
    # out from under it. For each such page, promote one of its inbound
    # pointers to become the new primary (reassign notebook_id/seq, drop
    # that now-redundant pointer row) instead of deleting it; the Scan it
    # came from gets promoted the same way, since Page.scan_id is NOT
    # NULL and can't survive its Scan being deleted either. Only pages
    # with no surviving pointer at all -- truly exclusive to this
    # project -- are actually deleted below.
    inbound_pointers = (
        db.query(NotebookPage)
        .filter(NotebookPage.page_id.in_(page_ids), NotebookPage.notebook_id.notin_(notebook_ids))
        .all()
    )
    promoted_page_ids: set[str] = set()
    promoted_scan_notebook: dict[str, str] = {}  # scan_id -> notebook_id its promoted page landed in
    seen_pages: set[str] = set()
    for pointer in inbound_pointers:
        if pointer.page_id in seen_pages:
            continue  # already promoted via an earlier pointer to the same page
        seen_pages.add(pointer.page_id)
        page = db.get(Page, pointer.page_id)
        page.notebook_id = pointer.notebook_id
        page.seq = pointer.seq
        promoted_page_ids.add(page.id)
        promoted_scan_notebook.setdefault(page.scan_id, pointer.notebook_id)
        db.delete(pointer)
    db.flush()

    # This project's own OUTBOUND pointers (pages it merely displays,
    # owned elsewhere) are never touched beyond removing the pointer
    # itself -- the owning project and its data are completely
    # unaffected by this project's deletion.
    db.query(NotebookPage).filter(NotebookPage.notebook_id.in_(notebook_ids)).delete(synchronize_session=False)

    doomed_page_ids = [pid for pid in page_ids if pid not in promoted_page_ids]
    run_ids = [r.id for r in db.query(Run.id).filter(Run.page_id.in_(doomed_page_ids)).all()]
    ocr_run_ids = [o.id for o in db.query(OcrRun.id).filter(OcrRun.page_id.in_(doomed_page_ids)).all()]
    entry_ids = [e.id for e in db.query(Entry.id).filter(Entry.notebook_id.in_(notebook_ids)).all()]
    person_ids = [p.id for p in db.query(Person.id).filter_by(project_id=project.id).all()]

    db.query(Mention).filter(Mention.person_id.in_(person_ids)).delete(synchronize_session=False)
    db.query(Span).filter(Span.run_id.in_(run_ids)).delete(synchronize_session=False)
    db.query(PageText).filter(PageText.page_id.in_(doomed_page_ids)).delete(synchronize_session=False)
    db.query(PagePicture).filter(PagePicture.page_id.in_(doomed_page_ids)).delete(synchronize_session=False)
    db.query(OcrRun).filter(OcrRun.id.in_(ocr_run_ids)).delete(synchronize_session=False)
    db.query(Run).filter(Run.id.in_(run_ids)).delete(synchronize_session=False)
    db.query(EntryPage).filter(EntryPage.entry_id.in_(entry_ids)).delete(synchronize_session=False)
    db.query(Entry).filter(Entry.id.in_(entry_ids)).delete(synchronize_session=False)
    db.query(Page).filter(Page.id.in_(doomed_page_ids)).delete(synchronize_session=False)

    for scan in db.query(Scan).filter(Scan.notebook_id.in_(notebook_ids)).all():
        promoted_to = promoted_scan_notebook.get(scan.id)
        if promoted_to is not None:
            scan.notebook_id = promoted_to
        else:
            db.delete(scan)
    db.query(Person).filter(Person.id.in_(person_ids)).delete(synchronize_session=False)
    db.query(Batch).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(Notebook).filter(Notebook.id.in_(notebook_ids)).delete(synchronize_session=False)
    db.query(ProjectMember).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(ActivitySession).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.query(IngestRun).filter_by(project_id=project.id).delete(synchronize_session=False)
    db.delete(project)


def remove_unused_originals(db: Session, project_id: str, dry_run: bool = False) -> list[Path]:
    """Deletes a deleted project's downloaded originals
    (<data dir>/originals/<project id>/) -- except any file a remaining
    scan still points at: delete_project hands a page another project was
    using over to that project, scan and all, and the scan keeps pointing
    at its original here. (A local-folder project's originals are the
    user's own files, read in place elsewhere, and never touched.)

    Call only AFTER the project's deletion is committed: removing a file
    for a delete that then failed would lose it for good, while a file
    left behind by a removal that fails is merely untidy (prune_originals
    sweeps it up). Returns the files removed (or, with dry_run, that
    would be).
    """
    folder = originals_folder(project_id)
    if not folder.is_dir():
        return []
    # Every remaining scan's original, as the real file on disk -- not the
    # path's text, which can reach the same file more than one way.
    in_use = {os.path.realpath(ref) for (ref,) in db.query(Scan.source_ref)}

    removed = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        # A staged Drive edit (ingest's "<original>.pending") goes with its original.
        original = str(path)[: -len(".pending")] if path.name.endswith(".pending") else str(path)
        if os.path.realpath(original) in in_use:
            continue
        if not dry_run:
            path.unlink()
        removed.append(path)
    if not dry_run:
        for directory in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            _remove_if_empty(directory)
        _remove_if_empty(folder)
    return removed


def prune_originals(db: Session, dry_run: bool = False) -> dict[str, list[Path]]:
    """remove_unused_originals for every folder under <data dir>/originals
    whose project no longer exists -- for projects deleted before that
    cleanup existed, or whose cleanup failed. Never touches a live
    project's folder."""
    root = originals_folder("_").parent
    if not root.is_dir():
        return {}
    live = {pid for (pid,) in db.query(Project.id)}
    return {
        folder.name: remove_unused_originals(db, folder.name, dry_run=dry_run)
        for folder in sorted(root.iterdir())
        if folder.is_dir() and folder.name not in live
    }


def _remove_if_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass  # still holds an original a remaining scan uses
