"""`journal` CLI — manual commands matching the app's own buttons:
ingest, split, submit, collect, stitch, export, plus `auth google` for the
one-time OAuth consent flow. Every command takes --project; most take
--notebook.

Run via `docker compose exec api python -m cli <command>` or, inside the
container's venv, `journal <command>` if installed as a console script.
"""
from __future__ import annotations

import json

import typer

from app.db import SessionLocal
from app.models import Batch, Notebook, Project

app = typer.Typer(help="Journal transcription app CLI")


def _get_project(db, project: str) -> Project:
    row = db.query(Project).filter((Project.id == project) | (Project.name == project)).one_or_none()
    if row is None:
        typer.echo(f"No project matching '{project}'", err=True)
        raise typer.Exit(1)
    return row


def _get_notebook(db, project_row: Project, notebook: str) -> Notebook:
    row = (
        db.query(Notebook)
        .filter(Notebook.project_id == project_row.id)
        .filter((Notebook.id == notebook) | (Notebook.label == notebook))
        .one_or_none()
    )
    if row is None:
        typer.echo(f"No notebook matching '{notebook}' in project '{project_row.name}'", err=True)
        raise typer.Exit(1)
    return row


@app.command()
def ingest(project: str, drive_folder: str = typer.Option(None, help="Override the project's configured source")):
    from app.services.ingest import ingest_project

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        if drive_folder:
            project_row.source_path_or_folder_id = drive_folder
            db.commit()
        outcome = ingest_project(db, project_row)
        typer.echo(f"Ingested {len(outcome.new_scans)} new scans")
        if outcome.changed_files:
            typer.echo(f"Warning: {len(outcome.changed_files)} file(s) changed since last ingest: {', '.join(outcome.changed_files)}")
    finally:
        db.close()


@app.command()
def split(project: str, notebook: str):
    from app.routers.scans import score_pending_scans

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        notebook_row = _get_notebook(db, project_row, notebook)
        scored = score_pending_scans(db, notebook_row.id)
        typer.echo(f"Scored {scored} scans; review low-scoring ones in the split review grid")
    finally:
        db.close()


@app.command()
def submit(
    project: str,
    notebook: str = None,
    engine: str = "batch",
    model: str = None,
    # Explicit typer.Option, not a bare `= False` -- click 8.1.x's parameter
    # validation throws "Secondary flag is not valid for non-boolean flag"
    # when a bare-bool param is followed by another param declared with an
    # explicit custom flag name (--scan, --ignore-enabled-gate below).
    force: bool = typer.Option(False, "--force", help="Submit below the batch_min_pages holding threshold anyway."),
    scan: list[str] = typer.Option(
        None,
        "--scan",
        help="Limit to specific scan id(s) (repeatable). Only valid with --engine cli.",
    ),
    ignore_enabled_gate: bool = typer.Option(
        False,
        "--ignore-enabled-gate",
        help=(
            "Skip the transcription_enabled check for this one explicit, human-typed "
            "invocation. Only valid with --engine cli -- the batch engine and the "
            "worker's auto-submit tick (app/worker/worker.py's run_batch_auto_submit, "
            "which has no scan/notebook scoping and would otherwise sweep in every "
            "ready+human_reviewed page the moment the gate opens) always stay gated."
        ),
    ),
):
    from app.config import get_settings
    from app.models import Page, Run
    from app.services.batch_submit import submit_ready_pages
    from app.services.transcribe import (
        CliEngine,
        PageInput,
        TranscriptionDisabledError,
        UsageLimitError,
        require_transcription_enabled,
    )
    from app.services.pages_review import ensure_review_cache
    from app.services.transcription_results import attach_transcription

    if ignore_enabled_gate and engine != "cli":
        typer.echo("--ignore-enabled-gate is only valid with --engine cli", err=True)
        raise typer.Exit(1)
    if scan and engine != "cli":
        typer.echo("--scan is only valid with --engine cli", err=True)
        raise typer.Exit(1)

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        settings = get_settings(project_row.credential_owner_id)
        if not (engine == "cli" and ignore_enabled_gate):
            try:
                require_transcription_enabled(project_row.credential_owner_id)
            except TranscriptionDisabledError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(1)
        model = model or settings.journal_default_model

        notebook_row = _get_notebook(db, project_row, notebook) if notebook else None

        if engine == "batch":
            # The gate/threshold/actual-submit logic lives in
            # submit_ready_pages, shared with the HTTP route and the
            # worker's auto-submit tick.
            result = submit_ready_pages(db, project_row, notebook_id=notebook_row.id if notebook_row else None, model=model, force=force)
            if result.get("held"):
                typer.echo(f"Only {result['pages']} page(s) ready, below the {result['min_pages']}-page holding threshold -- pass --force to submit anyway")
            elif result["pages"] == 0:
                typer.echo("No pages ready to submit")
            else:
                typer.echo(f"Submitted {result['pages']} pages across {len(result['batches'])} batch(es)")
            return

        # Same human_reviewed gate as submit_ready_pages's batch path --
        # the CLI engine still spends real (Pro-plan) compute on
        # whatever it's given, so an unreviewed scan is no safer here.
        from app.models import Scan

        query = (
            db.query(Page)
            .join(Scan, Page.scan_id == Scan.id)
            .filter(Page.notebook.has(project_id=project_row.id), Page.status == "ready", Scan.human_reviewed.is_(True))
        )
        if notebook_row:
            query = query.filter(Page.notebook_id == notebook_row.id)
        if scan:
            query = query.filter(Scan.id.in_(scan))
        pages = query.all()
        if not pages:
            typer.echo("No pages ready to submit")
            return
        if scan:
            missing = set(scan) - {p.scan_id for p in pages}
            if missing:
                typer.echo(
                    f"Warning: no ready+human_reviewed page found for scan id(s): {', '.join(sorted(missing))}",
                    err=True,
                )
        if len(pages) < settings.batch_min_pages and not force:
            typer.echo(f"Only {len(pages)} page(s) ready, below the {settings.batch_min_pages}-page holding threshold -- pass --force to submit anyway")
            return

        if engine == "cli":
            try:
                cli_engine = CliEngine(project_row.credential_owner_id)
            except RuntimeError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(1)
            done = 0
            skipped = 0
            for page in pages:
                try:
                    result = cli_engine.transcribe_one(
                        PageInput(page_id=page.id, image_path=page.image_path, languages=project_row.languages),
                        model=model,
                    )
                except UsageLimitError:
                    typer.echo(f"Hit Pro usage limit after {done} pages; resume later with the same command")
                    break
                except (json.JSONDecodeError, KeyError) as exc:
                    # An occasional malformed/unparseable response from the
                    # model itself (confirmed live: an unescaped quote in
                    # transcribed text broke JSON parsing) -- one bad page
                    # shouldn't crash the whole batch and lose track of
                    # every page already committed before it. Left `ready`
                    # (nothing was written for it), so a later run just
                    # retries it like any other not-yet-done page.
                    typer.echo(f"Skipping page {page.id}: couldn't parse claude's response ({exc})", err=True)
                    skipped += 1
                    continue
                run = Run(page_id=page.id, engine="cli", model=model or "default", raw_json=result)
                db.add(run)
                db.flush()
                attach_transcription(db, page, run, result)
                done += 1
                db.commit()
                # Only safe once the transcription is actually committed
                # -- see app/services/pages_review.py's module docstring.
                ensure_review_cache(db, page)
            suffix = f", {skipped} skipped (malformed response -- retry later)" if skipped else ""
            typer.echo(f"Transcribed {done}/{len(pages)} pages via claude -p{suffix}")
        else:
            typer.echo(f"Unknown engine '{engine}'", err=True)
            raise typer.Exit(1)
    finally:
        db.close()


@app.command()
def backfill_review_cache(
    project: str = None,
    force: bool = typer.Option(False, "--force", help="Recompute even pages whose cache already matches their current OCR run."),
):
    """One-time (or re-runnable) backfill for app/services/pages_review.py's
    line-position/flag-bbox cache: every already-transcribed page normally
    gets this computed automatically the moment both its transcription
    and its OCR land (whichever finishes second), but a page transcribed
    and OCR'd *before* that caching existed has nothing cached yet.
    `--force` is for the other case: the fusion algorithm itself changed
    and existing cached positions should be recomputed, not just
    backfilled where missing.
    """
    from app.models import Notebook, Page
    from app.services.pages_review import ensure_review_cache

    db = SessionLocal()
    try:
        query = db.query(Page).filter(Page.status.in_(["transcribed", "reviewed"]))
        if project:
            project_row = _get_project(db, project)
            query = query.join(Notebook, Notebook.id == Page.notebook_id).filter(Notebook.project_id == project_row.id)
        pages = query.all()

        done = 0
        for page in pages:
            if force:
                accepted_run = next((r for r in page.runs if page.text and r.id == page.text.run_id), None)
                if accepted_run is not None:
                    accepted_run.cached_ocr_run_id = None
                    db.commit()
            ensure_review_cache(db, page)
            done += 1
        typer.echo(f"Checked {done} page(s)")
    finally:
        db.close()


@app.command()
def collect(project: str):
    from app.services.transcribe import BatchEngine

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        engine = BatchEngine(project_row.credential_owner_id)
        pending = db.query(Batch).filter_by(project_id=project_row.id, status="submitted").all()
        for batch in pending:
            if engine.poll(batch.api_batch_id) == "ended":
                batch.status = "ended"
        db.commit()
        ended = [b for b in pending if b.status == "ended"]
        typer.echo(f"{len(ended)} batch(es) ready to collect (use the API's /collect endpoint, or extend this command)")
    finally:
        db.close()


@app.command()
def stitch(project: str, notebook: str, dry_run: bool = typer.Option(False, "--dry-run")):
    from app.services.stitch import stitch_notebook

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        notebook_row = _get_notebook(db, project_row, notebook)
        entries = stitch_notebook(db, notebook_row, dry_run=dry_run)
        typer.echo(f"{'Would create' if dry_run else 'Created'} {len(entries)} entries")
    finally:
        db.close()


@app.command()
def export(
    project: str,
    notebook: str = None,
    all: bool = typer.Option(False, "--all"),
    format: str = "md",
    edition: str = "text",
):
    from pathlib import Path

    from app.config import get_settings
    from app.services import export as export_service

    settings = get_settings()
    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        notebooks = (
            db.query(Notebook).filter_by(project_id=project_row.id).all()
            if all
            else [_get_notebook(db, project_row, notebook)]
        )
        out_dir = Path(settings.journal_data_dir) / "exports" / project_row.id
        out_dir.mkdir(parents=True, exist_ok=True)

        for nb in notebooks:
            if format == "md":
                path = export_service.export_markdown(db, nb, out_dir / f"{nb.label}.md")
            elif format == "epub":
                path = export_service.export_epub(db, nb, out_dir / f"{nb.label}.epub", edition=edition)
            else:
                typer.echo(f"Unsupported format for CLI export: {format}", err=True)
                raise typer.Exit(1)
            typer.echo(f"Wrote {path}")
    finally:
        db.close()


auth_app = typer.Typer(help="One-time auth flows")
app.add_typer(auth_app, name="auth")


@auth_app.command("google")
def auth_google(user: str):
    """Runs the interactive OAuth consent flow (GOOGLE_AUTH_MODE=oauth
    only) for one admin's own credential -- `user` is their Authelia
    username (`auth_subject`) or user id, since credentials are per-admin
    now and there's no logged-in web session to infer it from here.
    """
    from app.models import User
    from app.services.drive_client import run_oauth_flow

    db = SessionLocal()
    try:
        user_row = db.query(User).filter((User.id == user) | (User.auth_subject == user)).one_or_none()
        if user_row is None:
            typer.echo(f"No user matching '{user}'", err=True)
            raise typer.Exit(1)
        run_oauth_flow(user_row.id)
        typer.echo(f"Google OAuth token cached for {user_row.auth_subject}.")
    finally:
        db.close()


if __name__ == "__main__":
    app()
