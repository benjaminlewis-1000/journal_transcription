"""
Puts one of backup.py's database snapshots back, safely. Run on the host:

    python3 backend/scripts/restore.py /path/to/daily/journal_YYYY-MM-DD.sqlite.zst

It:
1. decompresses the snapshot into the staging folder and checks it
   (SQLite's integrity check) -- before anything is stopped;
2. asks for a yes (or takes --yes);
3. stops the worker, then the api;
4. in a throwaway container on the data volume: keeps a copy of the
   database being replaced as /data/backups/journal-before-restore-<time>.db
   (through SQLite's backup API, so changes still in its -wal file are in
   the copy), deletes the -wal/-shm files, and only then moves the
   snapshot into place and checks it again. Copying a snapshot over the
   database while the old -wal file is still beside it -- what this
   script replaces said to do -- lets SQLite replay newer changes onto the
   older snapshot and corrupt it;
5. starts the api, migrates (a snapshot can be older than the code),
   restarts the api, starts the worker;
6. runs `cli check-originals --no-repair`, which lists any original the
   restored database names that isn't in the originals folder.

Settings and secrets are plain files: copy them back by hand from
settings_<date>/ and secrets_<date>/ if they're needed too.

The container and volume names are options so the whole thing can be
rehearsed on throwaway containers (it was, 2026-12-18).
"""

import argparse
import datetime
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup import STAGING_DIR, BackupError, check_snapshot  # noqa: E402

INCOMING_IN_VOLUME = "/data/.restore_incoming.db"

SWAP = r"""
import os, sqlite3, time
DB, INCOMING = "/data/journal.db", "/data/.restore_incoming.db"
if os.path.exists(DB):
    os.makedirs("/data/backups", exist_ok=True)
    keep = "/data/backups/journal-before-restore-%s.db" % time.strftime("%Y-%m-%d-%H%M%S")
    src, dst = sqlite3.connect(DB), sqlite3.connect(keep)
    src.backup(dst)
    dst.close(); src.close()
    print("kept the database being replaced as", keep)
for suffix in ("-wal", "-shm", "-journal"):
    if os.path.exists(DB + suffix):
        os.remove(DB + suffix)
        print("removed", DB + suffix)
os.replace(INCOMING, DB)
conn = sqlite3.connect(DB)
result = conn.execute("PRAGMA integrity_check").fetchall()
conn.close()
if result != [("ok",)]:
    raise SystemExit("restored database failed its integrity check: %r" % (result[:3],))
print("snapshot in place, integrity check ok")
"""


def docker(*args: str, check: bool = True, **kwargs) -> subprocess.CompletedProcess:
    print("+ docker", " ".join(a if len(a) < 80 else a[:77] + "..." for a in args))
    return subprocess.run(["docker", *args], check=check, **kwargs)


def wait_running(name: str, seconds: int = 60) -> None:
    for _ in range(seconds):
        out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True)
        if out.stdout.strip() == "true":
            return
        time.sleep(1)
    raise SystemExit(f"{name} didn't start")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("snapshot", type=Path, help="a journal_<date>.sqlite.zst from the backup folder")
    parser.add_argument("--yes", action="store_true", help="don't ask before stopping the app")
    parser.add_argument("--api-container", default="journal_api")
    parser.add_argument("--worker-container", default="journal_worker")
    parser.add_argument("--volume", default="journal_transcription_data")
    args = parser.parse_args()

    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    staged = STAGING_DIR / "restore_incoming.db"
    subprocess.run(["zstd", "-q", "-d", "-f", str(args.snapshot), "-o", str(staged)], check=True)
    try:
        facts = check_snapshot(staged)
    except BackupError as exc:
        staged.unlink(missing_ok=True)
        raise SystemExit(f"Not restoring: {exc}")
    print(f"{args.snapshot.name}: integrity ok, {facts['pages']} pages, schema {facts['alembic_version']}")

    if not args.yes:
        answer = input(f"Stop {args.worker_container} and {args.api_container} and put this snapshot in place? [y/N] ")
        if answer.strip().lower() != "y":
            staged.unlink(missing_ok=True)
            print("Nothing changed.")
            return 1

    image = subprocess.run(
        ["docker", "inspect", "-f", "{{.Config.Image}}", args.api_container], capture_output=True, text=True, check=True
    ).stdout.strip()
    docker("stop", args.worker_container)
    docker("stop", args.api_container)

    helper = f"journal_restore_{datetime.datetime.now():%Y%m%d%H%M%S}"
    try:
        docker("create", "--name", helper, "-v", f"{args.volume}:/data", image, "python", "-c", SWAP, stdout=subprocess.DEVNULL)
        docker("cp", str(staged), f"{helper}:{INCOMING_IN_VOLUME}")
        docker("start", "-a", helper)
        if subprocess.run(["docker", "inspect", "-f", "{{.State.ExitCode}}", helper], capture_output=True, text=True).stdout.strip() != "0":
            raise SystemExit(f"The swap failed (see above). {args.api_container} and {args.worker_container} are stopped.")
    finally:
        docker("rm", "-f", helper, check=False, stdout=subprocess.DEVNULL)
        staged.unlink(missing_ok=True)

    docker("start", args.api_container)
    wait_running(args.api_container)
    if docker("exec", "-w", "/app", args.api_container, "alembic", "upgrade", "head", check=False).returncode != 0:
        raise SystemExit(
            f"\nThe snapshot is in place but couldn't be migrated to this code's schema (see above). "
            f"{args.worker_container} is left stopped. Fix the cause and run this again -- it starts over from "
            f"the snapshot. The database it replaced is in /data/backups/journal-before-restore-*.db."
        )
    docker("restart", args.api_container)  # its workers loaded before the migration
    wait_running(args.api_container)
    docker("start", args.worker_container)

    print("\nChecking the restored database's originals:")
    check = docker("exec", args.api_container, "python", "-m", "cli", "check-originals", "--no-repair", check=False)
    print("\nRestored." if check.returncode == 0 else "\nRestored, but some originals need attention (above).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
