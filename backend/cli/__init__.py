"""`journal` CLI — manual commands matching the app's own buttons:
ingest, split, submit, collect, stitch, export, plus `auth google` for the
one-time OAuth consent flow. Every command takes --project; most take
--notebook.

Run via `docker compose exec api python -m cli <command>` or, inside the
container's venv, `journal <command>` if installed as a console script.
"""
from __future__ import annotations

import typer

from app.db import SessionLocal
from app.models import Batch, Notebook, Project, Scan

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
    engine: str = None,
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
    from app.services.batch_submit import submit_ready_pages, submit_ready_pages_via_cli

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        settings = get_settings(project_row.credential_owner_id)
        # No --engine passed: honor the admin's own configured default
        # rather than silently always meaning the Batch API -- that
        # mismatch (this used to just hardcode "batch" here) is exactly
        # what let an admin's "claude -p" choice go unused everywhere
        # that reads this default.
        engine = engine or settings.journal_default_engine

        if ignore_enabled_gate and engine != "cli":
            typer.echo("--ignore-enabled-gate is only valid with --engine cli", err=True)
            raise typer.Exit(1)
        if scan and engine != "cli":
            typer.echo("--scan is only valid with --engine cli", err=True)
            raise typer.Exit(1)

        model = model or settings.journal_default_model
        notebook_row = _get_notebook(db, project_row, notebook) if notebook else None

        try:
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

            if engine == "cli":
                # max_pages=None: a human explicitly ran this command, so
                # "process everything, I'll see the usage-limit stop if
                # it happens" -- not the worker auto-submit tick's own
                # slow, bounded drip. check_enabled is the only thing
                # --ignore-enabled-gate actually controls.
                result = submit_ready_pages_via_cli(
                    db,
                    project_row,
                    notebook_id=notebook_row.id if notebook_row else None,
                    model=model,
                    force=force,
                    scan_ids=list(scan) if scan else None,
                    check_enabled=not ignore_enabled_gate,
                )
                for missing_id in result.get("missing_scan_ids", []):
                    typer.echo(f"Warning: no ready+human_reviewed page found for scan id: {missing_id}", err=True)
                if result.get("held"):
                    typer.echo(f"Only {result['pages']} page(s) ready, below the {result['min_pages']}-page holding threshold -- pass --force to submit anyway")
                elif result["pages"] == 0:
                    typer.echo("No pages ready to submit")
                else:
                    suffix = f", {result['skipped']} failed (each is retried, up to 3 tries; last error: {result['last_failure']})" if result["skipped"] else ""
                    if result.get("unreachable"):
                        typer.echo(f"Transcribed {result['done']}/{result['pages']} pages via claude -p{suffix} -- then: {result['unreachable']}")
                    elif result["usage_limit_hit"]:
                        typer.echo(f"Transcribed {result['done']}/{result['pages']} pages via claude -p{suffix} -- hit Pro usage limit, resume later with the same command")
                    elif result.get("credential_error"):
                        typer.echo(f"Transcribed {result['done']}/{result['pages']} pages via claude -p{suffix} -- then: {result['credential_error']}")
                    elif result.get("cap_hit"):
                        typer.echo(f"Transcribed {result['done']}/{result['pages']} pages via claude -p{suffix} -- stopped early: {result['cap_hit']}")
                    else:
                        typer.echo(f"Transcribed {result['done']}/{result['pages']} pages via claude -p{suffix}")
                return

            typer.echo(f"Unknown engine '{engine}'", err=True)
            raise typer.Exit(1)
        except RuntimeError as exc:
            # Covers both TranscriptionDisabledError (a RuntimeError
            # subclass -- see require_transcription_enabled) and
            # CliEngine's own "no credential uploaded" failure; str(exc)
            # already has the right message for either case.
            typer.echo(str(exc), err=True)
            raise typer.Exit(1)
    finally:
        db.close()


@app.command()
def backfill_review_cache(
    project: str = None,
    force: bool = typer.Option(False, "--force", help="Recompute even pages whose cache already matches their current OCR run."),
    lines_only: bool = typer.Option(
        False, "--lines-only", help="Work every page's line positions out again, leaving flag boxes as they are (after line placement changed)."
    ),
):
    """One-time (or re-runnable) backfill for app/services/pages_review.py's
    line-position/flag-bbox cache: every already-transcribed page normally
    gets this computed automatically the moment both its transcription
    and its OCR land (whichever finishes second), but a page transcribed
    and OCR'd *before* that caching existed has nothing cached yet.
    `--force` is for the other case: the fusion algorithm itself changed
    and existing cached positions should be recomputed, not just
    backfilled where missing. `--lines-only` redoes just the line
    positions (fast: no flag search), for when only the way lines are
    placed changed (audit #30); a page out of date anyway gets everything.
    """
    from app.models import Notebook, Page
    from app.services.pages_review import ensure_review_cache, refresh_line_positions

    # `is True`: called directly (as the tests do), an option left out
    # arrives as typer's OptionInfo, which is truthy.
    lines_only = lines_only is True
    if force is True and lines_only:
        raise typer.BadParameter("--force and --lines-only don't go together: --force already redoes everything")

    db = SessionLocal()
    try:
        query = db.query(Page).filter(Page.status.in_(["transcribed", "reviewed"]))
        if project:
            project_row = _get_project(db, project)
            query = query.join(Notebook, Notebook.id == Page.notebook_id).filter(Notebook.project_id == project_row.id)
        pages = query.all()

        done = 0
        for page in pages:
            if lines_only:
                refresh_line_positions(db, page)
                done += 1
                continue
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
def prune_originals(dry_run: bool = typer.Option(False, "--dry-run", help="List what would be removed without removing it.")):
    """Removes downloaded originals left behind by deleted projects (any
    folder under <data dir>/originals whose project is gone), keeping any
    file a remaining scan still uses. A project deleted from the app
    cleans up its own folder; this catches older deletions and failures.
    """
    from app.services.project_delete import prune_originals as prune

    db = SessionLocal()
    try:
        result = prune(db, dry_run=dry_run)
    finally:
        db.close()
    verb = "Would remove" if dry_run else "Removed"
    for project_id, files in result.items():
        size = sum(f.stat().st_size for f in files) if dry_run else None
        extra = f" ({size // 2**20} MB)" if size is not None else ""
        typer.echo(f"{verb} {len(files)} file(s) from the folder of deleted project {project_id}{extra}")
    if not result:
        typer.echo("No folders from deleted projects.")


@app.command("check-originals")
def check_originals_command(
    full: bool = typer.Option(False, "--full", help="Re-hash every original now, not just the ones due."),
    repair: bool = typer.Option(True, "--repair/--no-repair", help="Re-download a missing or changed Drive original."),
):
    """Checks every scan's original is there and unchanged (sha256 against
    what was ingested) -- what the worker does a slice of each minute --
    and lists any with a problem."""
    from app.services.originals_check import check_originals

    db = SessionLocal()
    try:
        result = check_originals(db, hash_budget_seconds=None, full=full, repair=repair)
        typer.echo(f"{result.total} originals, {result.hashed} hashed now.")
        for filename in result.repaired:
            typer.echo(f"  re-downloaded from Drive: {filename}")
        if result.repairs_held:
            typer.echo("  Too many missing at once to re-download -- is JOURNAL_ORIGINALS_DIR the right folder?")
        troubled = db.query(Scan).filter(Scan.original_problem.isnot(None)).order_by(Scan.source_ref).all()
        for scan in troubled:
            typer.echo(f"  {scan.original_problem}: {scan.source_ref}\n    {scan.original_problem_note}")
        typer.echo(f"{result.missing} missing, {result.changed} changed." if troubled else "All present and unchanged.")
    finally:
        db.close()
    if troubled:
        raise typer.Exit(1)


@app.command()
def collect(project: str):
    """Collects every finished batch now, the same way the worker does on
    its own. (This used to only mark a finished batch "ended" -- a status
    nothing collects from, since the worker and the /collect route only
    take "submitted" batches -- stranding its pages at "submitted".)"""
    from app.services.batch_collect import collect_batch_results

    db = SessionLocal()
    try:
        project_row = _get_project(db, project)
        pending = db.query(Batch).filter_by(project_id=project_row.id, status="submitted").all()
        for batch in pending:
            result = collect_batch_results(db, batch)
            if result["status"] == "ended":
                typer.echo(f"batch {batch.id}: collected {result['collected']} page(s), skipped {result['skipped']}")
            elif result["status"] == "incomplete":
                typer.echo(
                    f"batch {batch.id}: collected {result['collected']} page(s), but {result['missing']} "
                    "were missing from the download -- run again to download it again"
                )
            else:
                typer.echo(f"batch {batch.id}: still {result['status']}")
        if not pending:
            typer.echo("No submitted batches to collect.")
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
