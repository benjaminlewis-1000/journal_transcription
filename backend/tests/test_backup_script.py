"""backend/scripts/backup.py (host cron), with docker faked and zstd real."""
import importlib.util
import json
import re
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup.py"
pytestmark = pytest.mark.skipif(shutil.which("zstd") is None, reason="needs the zstd command")


@pytest.fixture
def backup(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("backup_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(module, "STAGING_DIR", tmp_path / "staging")
    monkeypatch.setattr(module, "SECRETS_DIR", tmp_path / "repo" / "secrets")
    monkeypatch.setattr(module, "ENV_FILE", tmp_path / "repo" / ".env")
    (tmp_path / "repo" / "secrets" / "admin-1").mkdir(parents=True)
    (tmp_path / "repo" / "secrets" / "admin-1" / "google.json").write_text("{}")
    (tmp_path / "repo" / ".env").write_text("JOURNAL_SECRET_KEY=x\n")
    return module


def _good_db(path: Path, pages: int = 3) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE pages (id TEXT)")
    conn.executemany("INSERT INTO pages VALUES (?)", [(str(i),) for i in range(pages)])
    conn.execute("CREATE TABLE alembic_version (version_num TEXT)")
    conn.execute("INSERT INTO alembic_version VALUES ('d4f6b8a0c2e3')")
    conn.commit()
    conn.close()


class FakeDocker:
    """Answers the docker commands backup.py runs, as a running api
    container whose DB snapshot is `snapshot` (a function writing it)."""

    def __init__(self, snapshot=_good_db, running=True, status=None):
        self.snapshot = snapshot
        self.running = running
        self.status = status
        self.written_status = None

    def __call__(self, *args, check=True, **kwargs):
        def done(code=0, out=""):
            if check and code:
                raise subprocess.CalledProcessError(code, ["docker", *args], output=out, stderr="fake failure")
            return subprocess.CompletedProcess(["docker", *args], code, out, "")

        if args[0] == "inspect":
            return done(out="true\n" if self.running else "false\n")
        if args[:2] == ("exec", "-i"):
            self.written_status = json.loads(kwargs["input"])
            return done()
        if args[0] == "exec" and args[2] == "cat":
            return done(out=json.dumps(self.status)) if self.status else done(code=1)
        if args[0] == "exec" and args[2] == "test":
            return done(code=0 if args[-1] == "/data/settings" else 1)
        if args[0] == "exec":
            return done()
        if args[0] == "cp":
            source, dest = args[1].split(":", 1)[1], Path(args[2])
            if source.endswith(".db"):
                self.snapshot(dest)
            else:
                dest.mkdir(parents=True)
                (dest / "admin-1.json").write_text("{}")
            return done()
        raise AssertionError(f"unexpected docker call {args}")


def _old_backups(backup, days):
    daily = backup.BACKUP_DIR / "daily"
    daily.mkdir(parents=True)
    for day in range(1, days + 1):
        (daily / f"journal_2026-11-{day:02d}.sqlite.zst").write_bytes(b"old")
    return daily


def test_a_good_snapshot_is_kept_checked_and_old_ones_pruned(backup, monkeypatch):
    docker = FakeDocker()
    monkeypatch.setattr(backup, "_docker", docker)
    daily = _old_backups(backup, 9)

    assert backup.main() == 0

    kept = sorted(p.name for p in daily.glob("journal_*"))
    assert len(kept) == backup.DAILY_RETENTION
    newest = daily / kept[-1]
    # Today's, just written: named for the date, whatever the year.
    assert re.fullmatch(r"journal_\d{4}-\d{2}-\d{2}\.sqlite\.zst", newest.name) and newest.name != "journal_2026-11-09.sqlite.zst"
    restored = backup.STAGING_DIR / "restored.db"
    subprocess.run(["zstd", "-q", "-d", str(newest), "-o", str(restored)], check=True)
    assert backup.check_snapshot(restored) == {"pages": 3, "alembic_version": "d4f6b8a0c2e3"}
    assert docker.written_status["ok"] is True
    assert docker.written_status["db"]["pages"] == 3
    assert not list(daily.glob(".partial_*"))


def test_a_snapshot_failing_its_check_is_not_kept_and_nothing_is_pruned(backup, monkeypatch):
    docker = FakeDocker(snapshot=lambda path: path.write_bytes(b"SQLite format 3\0" + b"\x00" * 100))
    monkeypatch.setattr(backup, "_docker", docker)
    daily = _old_backups(backup, 9)

    assert backup.main() == 1

    assert sorted(p.name for p in daily.glob("journal_*")) == [f"journal_2026-11-{d:02d}.sqlite.zst" for d in range(1, 10)]
    assert not list(daily.glob(".partial_*"))
    assert docker.written_status["ok"] is False
    assert docker.written_status["errors"][0].startswith("db: ")


def test_a_failure_keeps_the_time_of_the_last_good_backup(backup, monkeypatch):
    docker = FakeDocker(running=False, status={"ok": True, "last_success_at": "2026-12-17T02:25:00+00:00"})
    monkeypatch.setattr(backup, "_docker", docker)

    assert backup.main() == 1

    assert docker.written_status["last_success_at"] == "2026-12-17T02:25:00+00:00"
    assert any("isn't running" in e for e in docker.written_status["errors"])


def test_check_snapshot_rejects_a_damaged_database(backup, tmp_path):
    db = tmp_path / "x.db"
    _good_db(db, pages=500)
    data = bytearray(db.read_bytes())
    data[4096:8192] = b"\xff" * 4096  # garble a page
    db.write_bytes(bytes(data))

    with pytest.raises(backup.BackupError):
        backup.check_snapshot(db)


def test_the_originals_folder_is_never_touched(backup, monkeypatch):
    """The live originals sit in the backup folder; retention must only
    ever look inside daily/ and weekly/."""
    monkeypatch.setattr(backup, "_docker", FakeDocker())
    originals = backup.BACKUP_DIR / "originals" / "project-1"
    originals.mkdir(parents=True)
    for name in ("journal_old.jpg", "settings_x.jpg", "secrets_y.jpg", "a.jpg"):
        (originals / name).write_bytes(b"pixels")
    _old_backups(backup, 9)

    backup.main()

    assert sorted(p.name for p in originals.iterdir()) == ["a.jpg", "journal_old.jpg", "secrets_y.jpg", "settings_x.jpg"]


@pytest.mark.parametrize("prefix", ["secrets_", "settings_"])  # a settings file can hold an API key
def test_credential_copies_are_readable_by_their_owner_only(backup, monkeypatch, prefix):
    monkeypatch.setattr(backup, "_docker", FakeDocker())
    daily = backup.BACKUP_DIR / "daily"
    older = daily / f"{prefix}2026-11-01"
    older.mkdir(parents=True)
    older.chmod(0o775)
    (older / "old.json").write_text("old")
    (older / "old.json").chmod(0o664)

    backup.main()

    copies = list(daily.glob(f"{prefix}*"))
    assert len(copies) == 2
    for copy in copies:
        for path in [copy, *copy.rglob("*")]:
            assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path


def test_settings_include_whichever_overrides_exist(backup, monkeypatch):
    monkeypatch.setattr(backup, "_docker", FakeDocker())

    backup.main()

    [settings] = (backup.BACKUP_DIR / "daily").glob("settings_*")
    assert (settings / "settings" / "admin-1.json").exists()
    assert not (settings / "settings_overrides.json").exists()  # none in the fake container


def test_a_compressed_file_that_does_not_test_clean_is_not_kept(backup, monkeypatch):
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if cmd[0] == "zstd" and "-o" in cmd:  # compression "succeeds" but writes junk
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"not zstd")
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, *args, **kwargs)

    docker = FakeDocker()
    monkeypatch.setattr(backup, "_docker", docker)
    monkeypatch.setattr(backup.subprocess, "run", run)
    daily = _old_backups(backup, 9)

    assert backup.main() == 1

    assert len(list(daily.glob("journal_*"))) == 9  # nothing kept, nothing pruned
    assert not list(daily.glob(".partial_*"))
    assert docker.written_status["ok"] is False
