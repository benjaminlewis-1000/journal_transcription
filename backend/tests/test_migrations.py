"""The migrations build the database models.py describes, and d2f4a6c8e0b3
(projects.credential_owner_id's foreign key, page_pictures' required
timestamps) keeps every row and every link.

Every other test builds its tables straight from models.py, so nothing
else notices when the migrations build something different. That's how
the live projects table went a month without the foreign key models.py
gives it (audit F). These run the real migrations, through alembic in a
subprocess as the live upgrade does, on throwaway files.
"""
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.db import Base
from app.models import Notebook, Page, PagePicture, Project, ProjectMember, Scan, User

BACKEND = Path(__file__).resolve().parents[1]
BEFORE = "c9e1a3b5d7f2"
REVISION = "d2f4a6c8e0b3"
MIGRATION_FILE = BACKEND / "alembic" / "versions" / "d2f4a6c8e0b3_credential_owner_fk_and_picture_timestamps.py"


def _alembic(db: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "JOURNAL_DATABASE_URL": f"sqlite:///{db}",
        "JOURNAL_DATA_DIR": str(db.parent / "data"),
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True
    )


def _migrate(db: Path, *args: str) -> None:
    result = _alembic(db, *args)
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A blank database migrated to just before d2f4a6c8e0b3, and the same
    one migrated to head. Each test works on its own copy."""
    folder = tmp_path_factory.mktemp("migrations")
    (folder / "data").mkdir()
    before = folder / "before.db"
    _migrate(before, "upgrade", BEFORE)
    head = folder / "head.db"
    shutil.copy(before, head)
    _migrate(head, "upgrade", "head")
    return {"before": before, "head": head}


def _copy(built, which: str, tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir(exist_ok=True)
    path = tmp_path / f"{which}.db"
    shutil.copy(built[which], path)
    return path


def _engine(path: Path, foreign_keys: bool = True):
    """An engine like the app's (app/db.py): foreign keys on."""
    engine = create_engine(f"sqlite:///{path}")
    if foreign_keys:
        @event.listens_for(engine, "connect")
        def _on(dbapi_connection, _):
            dbapi_connection.execute("PRAGMA foreign_keys=ON")
    return engine


def _fill(path: Path) -> None:
    """A small project: an admin who owns its credentials, a helper who is a
    member, a notebook, a scan, a page and a boxed picture."""
    engine = _engine(path)
    with Session(engine) as s:
        s.add_all([
            User(id="u-admin", auth_subject="admin", display_name="Admin", is_admin=True),
            User(id="u-helper", auth_subject="helper", display_name="Helper"),
        ])
        s.flush()
        s.add(Project(id="p1", name="Journal", source_type="local",
                      source_path_or_folder_id="/scans", credential_owner_id="u-admin"))
        s.flush()
        s.add_all([
            ProjectMember(project_id="p1", user_id="u-helper", role="editor"),
            Notebook(id="n1", project_id="p1", label="Book 1", sort_key="1"),
        ])
        s.flush()
        s.add(Scan(id="s1", notebook_id="n1", filename="001.jpg", source_ref="/scans/001.jpg", file_hash="abc"))
        s.flush()
        s.add(Page(id="pg1", scan_id="s1", notebook_id="n1", seq=1, crop={"rotation": 0, "left": 0, "right": 100}))
        s.flush()
        s.add(PagePicture(id="pic1", page_id="pg1", x0=1, y0=2, x1=30, y1=40, created_by="u-admin"))
        s.commit()
    engine.dispose()


def _snapshot(path: Path):
    """Every row of every table, every index and every foreign key."""
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    tables = [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' AND name != 'alembic_version' ORDER BY name"
    )]
    rows = {
        t: sorted((tuple(sorted(dict(r).items())) for r in c.execute(f'SELECT * FROM "{t}"')), key=repr)
        for t in tables
    }
    indexes = {
        t: sorted(
            (name, unique, tuple(i[2] for i in c.execute(f'PRAGMA index_info("{name}")')))
            for _, name, unique, *_ in c.execute(f'PRAGMA index_list("{t}")')
        )
        for t in tables
    }
    links = {t: sorted(tuple(r)[2:7] for r in c.execute(f'PRAGMA foreign_key_list("{t}")')) for t in tables}
    c.close()
    return {"rows": rows, "indexes": indexes, "links": links}


def _required(path: Path, table: str) -> dict[str, bool]:
    c = sqlite3.connect(path)
    out = {name: bool(notnull) for _, name, _, notnull, *_ in c.execute(f'PRAGMA table_info("{table}")')}
    c.close()
    return out


def _picture(path: Path, picture_id: str) -> dict:
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    out = dict(c.execute("SELECT * FROM page_pictures WHERE id = ?", (picture_id,)).fetchone())
    c.close()
    return out


def _version(path: Path) -> str:
    c = sqlite3.connect(path)
    out = c.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    c.close()
    return out


def _differences(path: Path) -> list[tuple]:
    """What `alembic check` would report, as (kind, table, column)."""
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    engine.dispose()
    out = []
    for item in diff:
        for op in item if isinstance(item, list) else [item]:
            if op[0] == "add_fk":
                out.append(("add_fk", op[1].table.name, ",".join(c.name for c in op[1].columns)))
            elif op[0].startswith("modify_"):
                out.append((op[0], op[2], op[3]))
            else:
                out.append((op[0], repr(op[1:])))
    return sorted(out)


def test_the_migrations_build_what_models_py_describes(built):
    """A model change without its migration, or a migration that builds
    something else, fails here."""
    assert _differences(built["head"]) == []


def test_the_check_sees_what_the_live_database_was_missing(built):
    """The comparison isn't empty by accident: before d2f4a6c8e0b3 it finds
    exactly what `alembic check` reported on the live database. (Tables
    later migrations add, such as review_positions, aren't there yet
    either.)"""
    assert [d for d in _differences(built["before"]) if d[0] != "add_table"] == [
        ("add_fk", "projects", "credential_owner_id"),
        ("modify_nullable", "page_pictures", "created_at"),
        ("modify_nullable", "page_pictures", "updated_at"),
    ]


def test_a_projects_credential_owner_must_be_a_real_user(built, tmp_path):
    db = _copy(built, "head", tmp_path)
    engine = _engine(db)
    with Session(engine) as s:
        s.add(User(id="u-admin", auth_subject="admin", display_name="Admin", is_admin=True))
        s.flush()
        s.add(Project(id="p1", name="Journal", source_type="local",
                      source_path_or_folder_id="/scans", credential_owner_id="u-admin"))
        s.commit()

        s.add(Project(id="p2", name="Other", source_type="local",
                      source_path_or_folder_id="/x", credential_owner_id="u-nobody"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

        # An admin whose credentials a project uses can't be deleted...
        with pytest.raises(IntegrityError):
            s.execute(text("DELETE FROM users WHERE id = 'u-admin'"))
            s.commit()
        s.rollback()

        # ...until the project is handed to another admin.
        s.add(User(id="u-next", auth_subject="next", display_name="Next", is_admin=True))
        s.flush()
        s.get(Project, "p1").credential_owner_id = "u-next"
        s.commit()
        s.execute(text("DELETE FROM users WHERE id = 'u-admin'"))
        s.commit()

        # No owner is still allowed: it means "predates the column".
        s.add(Project(id="p3", name="Old", source_type="local", source_path_or_folder_id="/y"))
        s.commit()
    engine.dispose()


def test_upgrading_keeps_every_row_index_and_link(built, tmp_path):
    db = _copy(built, "before", tmp_path)
    _fill(db)
    before = _snapshot(db)

    _migrate(db, "upgrade", REVISION)
    after = _snapshot(db)

    assert after["rows"] == before["rows"]
    assert after["indexes"] == before["indexes"]
    assert before["links"].pop("projects") == []
    assert after["links"].pop("projects") == [("users", "credential_owner_id", "id", "NO ACTION", "NO ACTION")]
    assert after["links"] == before["links"]
    assert _required(db, "page_pictures")["created_at"] and _required(db, "page_pictures")["updated_at"]

    c = sqlite3.connect(db)
    assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("SELECT name FROM sqlite_master WHERE name LIKE '%alembic_tmp%'").fetchall() == []
    c.close()

    # The tables pointing at projects point at the rebuilt one: the app still
    # can't delete a project out from under its notebook and members.
    engine = _engine(db)
    with engine.connect() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("DELETE FROM projects WHERE id = 'p1'"))
    engine.dispose()


def test_downgrading_takes_both_rules_back_out_and_keeps_the_rows(built, tmp_path):
    db = _copy(built, "before", tmp_path)
    _fill(db)
    before = _snapshot(db)

    _migrate(db, "upgrade", REVISION)
    _migrate(db, "downgrade", BEFORE)
    assert _snapshot(db) == before
    assert not _required(db, "page_pictures")["created_at"]
    assert not _required(db, "page_pictures")["updated_at"]
    assert _differences(db) == _differences(built["before"])

    _migrate(db, "upgrade", "head")
    assert _differences(db) == []


def test_a_project_owned_by_a_missing_user_stops_the_upgrade_before_any_change(built, tmp_path):
    """An old backup being restored is migrated too. Never fill it in with
    NULL (every admin gets in): say which project, and change nothing."""
    db = _copy(built, "before", tmp_path)
    _fill(db)
    c = sqlite3.connect(db)
    c.execute("UPDATE projects SET credential_owner_id = 'u-gone'")
    c.execute("UPDATE page_pictures SET created_at = NULL")
    c.commit()
    c.close()
    before = _snapshot(db)

    result = _alembic(db, "upgrade", REVISION)

    assert result.returncode != 0
    assert "'Journal' (p1) has 'u-gone'" in result.stderr
    assert "Don't set it to NULL" in result.stderr
    assert _snapshot(db) == before
    assert _version(db) == BEFORE


def test_missing_picture_timestamps_are_filled_in(built, tmp_path):
    db = _copy(built, "before", tmp_path)
    _fill(db)
    c = sqlite3.connect(db)
    for pic, created, updated in [
        ("pic2", None, "2026-12-01 10:00:00.000000"),
        ("pic3", "2026-11-01 09:00:00.000000", None),
        ("pic4", None, None),
    ]:
        c.execute(
            "INSERT INTO page_pictures (id, page_id, x0, y0, x1, y1, created_at, updated_at) "
            "VALUES (?, 'pg1', 0, 0, 10, 10, ?, ?)", (pic, created, updated),
        )
    c.commit()
    c.close()
    kept = _picture(db, "pic1")

    _migrate(db, "upgrade", REVISION)

    assert _picture(db, "pic1") == kept  # had both
    engine = _engine(db)
    with Session(engine) as s:
        got = {p.id: (p.created_at, p.updated_at) for p in s.query(PagePicture)}
    engine.dispose()
    assert got["pic2"] == (datetime(2026, 12, 1, 10), datetime(2026, 12, 1, 10))
    assert got["pic3"] == (datetime(2026, 11, 1, 9), datetime(2026, 11, 1, 9))
    created, updated = got["pic4"]
    assert created == updated
    assert abs(created - utcnow()) < timedelta(minutes=5)


def test_the_upgrade_refuses_to_run_with_foreign_keys_on(built, tmp_path):
    """With them on, SQLite empties a table before dropping it, and every
    notebook and member points at a project, so the rebuild would fail
    partway through."""
    db = _copy(built, "before", tmp_path)
    _fill(db)
    before = _snapshot(db)
    spec = importlib.util.spec_from_file_location("migration_d2f4a6c8e0b3", MIGRATION_FILE)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = _engine(db)
    with engine.connect() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="needs foreign keys off"):
                migration.upgrade()
    engine.dispose()
    assert _snapshot(db) == before


def test_every_test_database_enforces_foreign_keys(db_session):
    """As every live connection does (app/db.py), so a test can't pass on
    something live refuses (audit #27)."""
    assert db_session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    db_session.add(Project(name="P", source_type="local", source_path_or_folder_id="/x", credential_owner_id="nobody"))
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_a_review_position_lets_go_of_a_deleted_page(built, tmp_path):
    """review_positions (e8b0c2d4f6a9), as migrated: deleting a page a
    reviewer's place points at empties the place instead of being
    refused."""
    db = _copy(built, "head", tmp_path)
    _fill(db)
    c = sqlite3.connect(db)
    c.execute("PRAGMA foreign_keys=ON")
    c.execute(
        "INSERT INTO review_positions (project_id, user_id, page_id, reviewed_at) "
        "VALUES ('p1', 'u-helper', 'pg1', '2026-12-30 12:00:00')"
    )
    c.execute("DELETE FROM page_pictures")
    c.execute("DELETE FROM pages WHERE id = 'pg1'")
    assert c.execute("SELECT project_id, user_id, page_id FROM review_positions").fetchall() == [("p1", "u-helper", None)]
    c.close()
