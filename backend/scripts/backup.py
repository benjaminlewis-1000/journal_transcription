"""
Nightly backup of this project's irreplaceable state, with daily/weekly
retention. Meant to run from HOST cron (see cronjob_backup.sh), not inside
any container.

Unlike finance_projections' backup.py, the SQLite DB here lives inside a
Docker-managed named volume (`journal_transcription_data`), not a host
bind mount -- there's no host path to open it from directly. So the DB
step runs sqlite3's backup API *inside* the running `journal_api`
container (writing a tmp snapshot back into the same /data volume), then
`docker cp`s that snapshot out to the host for compression, then deletes
the in-container tmp file. Safe to run against the live DB (WAL mode)
without stopping anything.

`docker cp`'s OUT path has to land under $HOME -- this host's Docker is
a snap install, confined so the daemon can't write straight to
/mnt/fast_storage (confirmed live: `docker cp` into a /mnt or /tmp path
fails with "permission denied" / "does not exist" even though the same
path is a perfectly normal, user-writable directory to every non-Docker
process). So every docker-cp destination below lands in STAGING_DIR
first, then gets moved into BACKUP_DIR with a plain filesystem move --
that second step is an ordinary user process, not Docker, so it's
unaffected by the confinement.

Only the DB, the per-admin settings overrides, and the two kinds of
on-disk secrets are backed up -- NOT /data/pages or /data/cache. Per a
live check of the running container (2026-12-03): /data/pages is fully
derived (JPEGs cut from the cache copy + the DB's rotation/split_x
fields -- reconstructable from those alone), and this install's one
project is Drive-sourced, so /data/cache is itself just a convenience
copy of files that still live in Drive (re-ingestable). The DB, settings,
and secrets are the only state with no durable copy anywhere else.

To restore a given day's DB snapshot:
    zstd -d /mnt/fast_storage/backups/journal_transcription/daily/journal_YYYY-MM-DD.sqlite.zst \
        -o /tmp/journal.db
    docker cp /tmp/journal.db journal_api:/data/journal.db
    docker compose restart api worker
"""

import datetime
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SECRETS_DIR = REPO_ROOT / "secrets"
ENV_FILE = REPO_ROOT / ".env"

API_CONTAINER = "journal_api"
DB_PATH_IN_CONTAINER = "/data/journal.db"
SETTINGS_DIR_IN_CONTAINER = "/data/settings"
TMP_SNAPSHOT_IN_CONTAINER = "/data/.backup_tmp_journal.db"

BACKUP_DIR = Path("/mnt/fast_storage/backups/journal_transcription")
STAGING_DIR = Path.home() / "journal_backup_staging"  # no leading dot: this host's snap-confined
# docker daemon denies docker-cp access to dotfiles/dot-dirs under $HOME
# specifically (confirmed live) -- a plain name is required, not just
# "under $HOME".
DAILY_RETENTION = 7
WEEKLY_RETENTION = 13  # ~3 months of Sunday snapshots, once daily ones age out
WEEKLY_PROMOTION_WEEKDAY = 6  # Sunday (datetime.weekday(): Mon=0 .. Sun=6)


def _container_running(name: str) -> bool:
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", name],
        capture_output=True, text=True,
    )
    return out.returncode == 0 and out.stdout.strip() == "true"


def _prune(directory: Path, prefix: str, keep: int) -> None:
    files = sorted(f for f in os.listdir(directory) if f.startswith(prefix))
    for stale in files[:-keep] if len(files) > keep else []:
        target = directory / stale
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()


def _backup_db(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> None:
    if not _container_running(API_CONTAINER):
        print(f"{API_CONTAINER} isn't running -- skipping DB backup.")
        return

    filename = f"journal_{date_str}.sqlite.zst"
    daily_path = daily_dir / filename
    tmp_host_path = STAGING_DIR / f".tmp_{filename}.sqlite"
    try:
        # sqlite3's .backup API via the stdlib, run inside the container
        # (it has the DB open already and python3 on PATH) -- online-safe
        # against a live WAL-mode DB, unlike a plain file copy.
        subprocess.run(
            [
                "docker", "exec", API_CONTAINER, "python", "-c",
                "import sqlite3; "
                f"s = sqlite3.connect({DB_PATH_IN_CONTAINER!r}); "
                f"d = sqlite3.connect({TMP_SNAPSHOT_IN_CONTAINER!r}); "
                "s.backup(d); d.close(); s.close()",
            ],
            check=True,
        )
        subprocess.run(
            ["docker", "cp", f"{API_CONTAINER}:{TMP_SNAPSHOT_IN_CONTAINER}", str(tmp_host_path)],
            check=True,
        )
        subprocess.run(["zstd", "-f", str(tmp_host_path), "-o", str(daily_path)], check=True)
    finally:
        subprocess.run(["docker", "exec", API_CONTAINER, "rm", "-f", TMP_SNAPSHOT_IN_CONTAINER])
        tmp_host_path.unlink(missing_ok=True)

    if is_weekly_day:
        shutil.copy2(daily_path, weekly_dir / filename)

    _prune(daily_dir, "journal_", DAILY_RETENTION)
    _prune(weekly_dir, "journal_", WEEKLY_RETENTION)
    print(f"DB backup complete: {daily_path}")


def _backup_settings(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> None:
    if not _container_running(API_CONTAINER):
        print(f"{API_CONTAINER} isn't running -- skipping settings backup.")
        return

    dest_subdir = f"settings_{date_str}"
    daily_dest = daily_dir / dest_subdir
    staged = STAGING_DIR / dest_subdir
    if staged.exists():
        shutil.rmtree(staged)
    result = subprocess.run(
        ["docker", "cp", f"{API_CONTAINER}:{SETTINGS_DIR_IN_CONTAINER}", str(staged)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"No settings overrides yet at {SETTINGS_DIR_IN_CONTAINER} -- skipping. ({result.stderr.strip()})")
        return

    if daily_dest.exists():
        shutil.rmtree(daily_dest)
    shutil.move(str(staged), str(daily_dest))

    if is_weekly_day:
        weekly_dest = weekly_dir / dest_subdir
        if weekly_dest.exists():
            shutil.rmtree(weekly_dest)
        shutil.copytree(daily_dest, weekly_dest)

    _prune(daily_dir, "settings_", DAILY_RETENTION)
    _prune(weekly_dir, "settings_", WEEKLY_RETENTION)
    print(f"Settings backup complete: {daily_dest}")


def _backup_secrets(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> None:
    # Per-admin uploaded credentials (secrets/) and the bootstrap .env --
    # small text/JSON files, no compression needed, same pattern as
    # finance_projections' OAuth secrets step.
    if not SECRETS_DIR.exists() and not ENV_FILE.exists():
        print("No secrets/ dir or .env file found -- skipping secrets backup.")
        return

    dest_subdir = f"secrets_{date_str}"
    daily_dest = daily_dir / dest_subdir
    if daily_dest.exists():
        shutil.rmtree(daily_dest)
    daily_dest.mkdir(parents=True)

    if SECRETS_DIR.exists():
        shutil.copytree(SECRETS_DIR, daily_dest / "secrets")
    if ENV_FILE.exists():
        shutil.copy2(ENV_FILE, daily_dest / ".env")

    if is_weekly_day:
        weekly_dest = weekly_dir / dest_subdir
        if weekly_dest.exists():
            shutil.rmtree(weekly_dest)
        shutil.copytree(daily_dest, weekly_dest)

    _prune(daily_dir, "secrets_", DAILY_RETENTION)
    _prune(weekly_dir, "secrets_", WEEKLY_RETENTION)
    print(f"Secrets backup complete: {daily_dest}")


def main():
    daily_dir = BACKUP_DIR / "daily"
    weekly_dir = BACKUP_DIR / "weekly"
    daily_dir.mkdir(parents=True, exist_ok=True)
    weekly_dir.mkdir(parents=True, exist_ok=True)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)

    today = datetime.datetime.now(datetime.timezone.utc)
    date_str = today.strftime("%Y-%m-%d")
    is_weekly_day = today.weekday() == WEEKLY_PROMOTION_WEEKDAY

    _backup_db(date_str, daily_dir, weekly_dir, is_weekly_day)
    _backup_settings(date_str, daily_dir, weekly_dir, is_weekly_day)
    _backup_secrets(date_str, daily_dir, weekly_dir, is_weekly_day)


if __name__ == "__main__":
    main()
