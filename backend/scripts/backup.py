"""
Nightly backup of this project's state that exists nowhere else, with
daily/weekly retention. Meant to run from HOST cron (see cronjob_backup.sh),
not inside any container. Restore with scripts/restore.py.

What goes into BACKUP_DIR/daily (and, on Sundays, BACKUP_DIR/weekly):
- journal_<date>.sqlite.zst -- the SQLite DB;
- settings_<date>/ -- the admin-editable settings: the global
  settings_overrides.json and the per-admin settings/ folder, whichever
  exist (a per-admin file can hold an Anthropic API key);
- secrets_<date>/ -- secrets/ (uploaded credentials) and the bootstrap
  .env.
Both settings and secrets copies are readable by their owner only.

Not copied: the scans' originals. They live in BACKUP_DIR/originals (the
app's JOURNAL_ORIGINALS_DIR, bind-mounted at /data/originals): the app's
only copy, already in this folder, so there's nothing to copy -- and the
off-site job copies them up without ever mirroring a deletion (see
docs/SETUP.md, "Originals folder"). Retention here only ever lists and
prunes daily/ and weekly/, never anything else in BACKUP_DIR.

The SQLite DB lives inside a Docker-managed named volume
(`journal_transcription_data`), with no host path to open it from. So the
DB step runs sqlite3's backup API *inside* the running `journal_api`
container (writing a tmp snapshot back into the same /data volume) -- safe
against the live WAL-mode DB without stopping anything -- then `docker
cp`s it out to the host.

`docker cp`'s OUT path has to land under $HOME -- this host's Docker is a
snap install, confined so the daemon can't write straight to the backup
folder (confirmed live: `docker cp` into a /mnt or /tmp path
fails with "permission denied" / "does not exist" even though the same
path is a perfectly normal, user-writable directory to every non-Docker
process). So every docker-cp destination below lands in STAGING_DIR first,
then gets moved into BACKUP_DIR with a plain filesystem move.

A DB snapshot only counts once SQLite's integrity check passes on it (here
on the host, after the copy out) and its compressed file tests clean; only
then are older ones pruned. Each of the three parts runs on its own, so one
failing doesn't stop the others. Any failure makes the script exit
non-zero, and every run records how it went in the app
(/data/backup_status.json, written through the api container), where the
admin banner shows a failed or stale backup -- so a broken backup is seen
in the app, not only in backup.log.
"""

import datetime
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SECRETS_DIR = REPO_ROOT / "secrets"
ENV_FILE = REPO_ROOT / ".env"

API_CONTAINER = "journal_api"
DB_PATH_IN_CONTAINER = "/data/journal.db"
SETTINGS_IN_CONTAINER = {  # what's copied -> its name in settings_<date>/
    "/data/settings": "settings",
    "/data/settings_overrides.json": "settings_overrides.json",
}
TMP_SNAPSHOT_IN_CONTAINER = "/data/.backup_tmp_journal.db"
STATUS_IN_CONTAINER = "/data/backup_status.json"



def _setting(name: str) -> str | None:
    """A value from the environment, else from the repo's .env (KEY=VALUE
    lines). Host paths live there, not in this public repo."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        lines = ENV_FILE.read_text().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("\"'") or None
    return None


# Where the backups go: JOURNAL_BACKUP_DIR (see .env.example).
BACKUP_DIR: Path | None = Path(_setting("JOURNAL_BACKUP_DIR")) if _setting("JOURNAL_BACKUP_DIR") else None
STAGING_DIR = Path.home() / "journal_backup_staging"  # no leading dot: this host's snap-confined
# docker daemon denies docker-cp access to dotfiles/dot-dirs under $HOME
# specifically (confirmed live) -- a plain name is required, not just
# "under $HOME".
DAILY_RETENTION = 7
WEEKLY_RETENTION = 13  # ~3 months of Sunday snapshots, once daily ones age out
WEEKLY_PROMOTION_WEEKDAY = 6  # Sunday (datetime.weekday(): Mon=0 .. Sun=6)


class BackupError(RuntimeError):
    pass


def _docker(*args: str, check: bool = True, **kwargs) -> subprocess.CompletedProcess:
    """Every docker call goes through here (tests replace it)."""
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, **kwargs)


def _require_running(name: str) -> None:
    out = _docker("inspect", "-f", "{{.State.Running}}", name, check=False)
    if out.returncode != 0 or out.stdout.strip() != "true":
        raise BackupError(f"{name} isn't running")


def _exists_in_container(path: str) -> bool:
    return _docker("exec", API_CONTAINER, "test", "-e", path, check=False).returncode == 0


def check_snapshot(path: Path) -> dict:
    """Raises BackupError unless `path` is a SQLite DB that passes
    integrity_check; returns a few facts about it for the status. Opened
    immutable: read-only, no locks, no -wal/-shm files."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchall()
            if result != [("ok",)]:
                raise BackupError(f"integrity check failed: {result[:3]}")
            pages = conn.execute("SELECT count(*) FROM pages").fetchone()[0]
            version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"snapshot isn't a readable database: {exc}") from None
    return {"pages": pages, "alembic_version": version}


def _prune(directory: Path, prefix: str, keep: int) -> None:
    files = sorted(f for f in os.listdir(directory) if f.startswith(prefix))
    for stale in files[:-keep] if len(files) > keep else []:
        target = directory / stale
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()


def _backup_db(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> dict:
    _require_running(API_CONTAINER)
    filename = f"journal_{date_str}.sqlite.zst"
    daily_path = daily_dir / filename
    partial = daily_dir / f".partial_{filename}"  # never counted (or pruned) as a backup
    tmp_host_path = STAGING_DIR / f".tmp_{filename}.sqlite"
    try:
        # sqlite3's .backup API via the stdlib, run inside the container
        # (it has python and the volume) -- online-safe against a live
        # WAL-mode DB, unlike a plain file copy.
        _docker(
            "exec", API_CONTAINER, "python", "-c",
            "import sqlite3; "
            f"s = sqlite3.connect({DB_PATH_IN_CONTAINER!r}); "
            f"d = sqlite3.connect({TMP_SNAPSHOT_IN_CONTAINER!r}); "
            "s.backup(d); d.close(); s.close()",
        )
        _docker("cp", f"{API_CONTAINER}:{TMP_SNAPSHOT_IN_CONTAINER}", str(tmp_host_path))
        facts = check_snapshot(tmp_host_path)
        subprocess.run(["zstd", "-q", "-f", str(tmp_host_path), "-o", str(partial)], check=True)
        subprocess.run(["zstd", "-q", "-t", str(partial)], check=True)
        os.replace(partial, daily_path)
    finally:
        _docker("exec", API_CONTAINER, "rm", "-f", TMP_SNAPSHOT_IN_CONTAINER, check=False)
        tmp_host_path.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)

    if is_weekly_day:
        shutil.copy2(daily_path, weekly_dir / filename)

    # Only now, with today's snapshot checked and in place.
    _prune(daily_dir, "journal_", DAILY_RETENTION)
    _prune(weekly_dir, "journal_", WEEKLY_RETENTION)
    print(f"DB backup complete: {daily_path} ({facts['pages']} pages, alembic {facts['alembic_version']})")
    return {"file": filename, **facts}


def _backup_settings(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> dict:
    _require_running(API_CONTAINER)
    dest_subdir = f"settings_{date_str}"
    daily_dest = daily_dir / dest_subdir
    staged = STAGING_DIR / dest_subdir
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True)

    copied = []
    for source, name in SETTINGS_IN_CONTAINER.items():
        if _exists_in_container(source):  # none yet is normal on a fresh install
            _docker("cp", f"{API_CONTAINER}:{source}", str(staged / name))
            copied.append(name)
    _owner_only(staged)  # before it's moved into place

    if daily_dest.exists():
        shutil.rmtree(daily_dest)
    shutil.move(str(staged), str(daily_dest))

    if is_weekly_day:
        weekly_dest = weekly_dir / dest_subdir
        if weekly_dest.exists():
            shutil.rmtree(weekly_dest)
        shutil.copytree(daily_dest, weekly_dest)
        _owner_only(weekly_dest)

    _prune(daily_dir, "settings_", DAILY_RETENTION)
    _prune(weekly_dir, "settings_", WEEKLY_RETENTION)
    for older in [*daily_dir.glob("settings_*"), *weekly_dir.glob("settings_*")]:
        _owner_only(older)  # copies made before they were locked down
    print(f"Settings backup complete: {daily_dest} ({', '.join(copied) or 'no overrides yet'})")
    return {"copied": copied}


def _owner_only(path: Path) -> None:
    """chmod go-rwx, recursively."""
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            target = Path(root) / name
            target.chmod(stat.S_IMODE(target.lstat().st_mode) & 0o700)
    path.chmod(stat.S_IMODE(path.stat().st_mode) & 0o700)


def _backup_secrets(date_str: str, daily_dir: Path, weekly_dir: Path, is_weekly_day: bool) -> dict:
    # Per-admin uploaded credentials (secrets/) and the bootstrap .env --
    # small text/JSON files, no compression needed.
    if not SECRETS_DIR.exists() and not ENV_FILE.exists():
        raise BackupError(f"neither {SECRETS_DIR} nor {ENV_FILE} exists")

    dest_subdir = f"secrets_{date_str}"
    daily_dest = daily_dir / dest_subdir
    if daily_dest.exists():
        shutil.rmtree(daily_dest)
    daily_dest.mkdir(parents=True, mode=0o700)

    if SECRETS_DIR.exists():
        shutil.copytree(SECRETS_DIR, daily_dest / "secrets")
    if ENV_FILE.exists():
        shutil.copy2(ENV_FILE, daily_dest / ".env")
    _owner_only(daily_dest)

    if is_weekly_day:
        weekly_dest = weekly_dir / dest_subdir
        if weekly_dest.exists():
            shutil.rmtree(weekly_dest)
        shutil.copytree(daily_dest, weekly_dest)
        _owner_only(weekly_dest)

    _prune(daily_dir, "secrets_", DAILY_RETENTION)
    _prune(weekly_dir, "secrets_", WEEKLY_RETENTION)
    for older in [*daily_dir.glob("secrets_*"), *weekly_dir.glob("secrets_*")]:
        _owner_only(older)  # copies made before they were locked down
    print(f"Secrets backup complete: {daily_dest}")
    return {}


def _read_status() -> dict:
    out = _docker("exec", API_CONTAINER, "cat", STATUS_IN_CONTAINER, check=False)
    try:
        return json.loads(out.stdout) if out.returncode == 0 else {}
    except json.JSONDecodeError:
        return {}


def _write_status(status: dict) -> None:
    """Atomically, through the api container: the status file sits in the
    data volume, which the host can't write to directly."""
    script = (
        "import os, sys; "
        f"p = {STATUS_IN_CONTAINER!r}; t = p + '.tmp'; "
        "open(t, 'w').write(sys.stdin.read()); os.replace(t, p)"
    )
    _docker("exec", "-i", API_CONTAINER, "python", "-c", script, input=json.dumps(status, indent=2))


def main() -> int:
    if BACKUP_DIR is None:
        message = f"JOURNAL_BACKUP_DIR isn't set (in the environment or {ENV_FILE}), so there's nowhere to put the backup"
        print(f"BACKUP FAILED -- {message}", file=sys.stderr)
        previous = _read_status()
        try:  # so the admin banner says so
            _write_status({**previous, "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "ok": False, "errors": [message]})
        except Exception:
            pass
        return 1
    daily_dir = BACKUP_DIR / "daily"
    weekly_dir = BACKUP_DIR / "weekly"
    daily_dir.mkdir(parents=True, exist_ok=True)
    weekly_dir.mkdir(parents=True, exist_ok=True)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)

    now = datetime.datetime.now(datetime.timezone.utc)
    date_str = now.strftime("%Y-%m-%d")
    is_weekly_day = now.weekday() == WEEKLY_PROMOTION_WEEKDAY

    results: dict[str, dict] = {}
    errors: list[str] = []
    for name, step in (("db", _backup_db), ("settings", _backup_settings), ("secrets", _backup_secrets)):
        try:
            results[name] = step(date_str, daily_dir, weekly_dir, is_weekly_day)
        except Exception as exc:  # each part on its own: one failing mustn't stop the others
            detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
            errors.append(f"{name}: {detail}")
            print(f"BACKUP FAILED -- {name}: {detail}", file=sys.stderr)

    finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
    previous = _read_status()
    status = {
        "finished_at": finished,
        "ok": not errors,
        "errors": errors,
        "last_success_at": finished if not errors else previous.get("last_success_at"),
        "db": results.get("db") or previous.get("db"),
        "backup_dir": str(BACKUP_DIR),
    }
    try:
        _write_status(status)
    except Exception as exc:
        print(f"Couldn't record this run in the app ({exc}) -- the admin banner will show the backup as stale.", file=sys.stderr)
        return 1
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
