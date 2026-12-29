import os
import tempfile

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  (registers all tables on Base.metadata)
from app.db import Base


@pytest.fixture()
def db_session():
    """A fresh SQLite file per test, not :memory:, since some code paths
    (ingest) open a second connection via a different session; tables are
    created directly from the models rather than via Alembic, since the
    migration itself isn't what's under test here.
    """
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    # Foreign keys on, as on every live connection (app/db.py). Without
    # them the deletion tests passed while deleting a project failed live
    # (audit #27). A test's project needs a real user as its credential
    # owner: `add_user`.
    @event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    # autoflush=False like app/db.py's SessionLocal: with the default (True)
    # a query sees changes not yet flushed, so code that only works with
    # autoflush passed here and misbehaved live (2026-12-18).
    session = sessionmaker(bind=engine, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
        os.remove(path)


@pytest.fixture()
def client(db_session, monkeypatch):
    """A TestClient wired to `db_session` instead of the real sqlite file at
    JOURNAL_DATABASE_URL. Production identity comes from calling Authelia's
    own `/api/verify` with the browser's session cookie (see
    `app.auth._verify_with_authelia`) — there's no real Authelia to call in
    tests, so that one function is monkeypatched to read
    `Remote-User`/`Remote-Groups` straight off the test request instead,
    standing in for what Authelia would have returned. `auth_headers()`
    below is unchanged either way.
    """
    import app.auth as auth_module
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app

    def _get_db():
        yield db_session

    monkeypatch.setattr(auth_module, "_verify_with_authelia", lambda request: request.headers)
    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def auth_headers(user: str, groups: str = "") -> dict:
    return {"Remote-User": user, "Remote-Groups": groups}


# A Page's cut area (Page.crop) for tests: the whole original, unturned.
# The right edge is wider than any test image; page_image.render clamps it
# to the picture's real width.
TEST_CROP = {"rotation": 0, "left": [0, 0], "right": [100000, 100000]}


def add_user(db, user_id: str, admin: bool = True):
    """The user `user_id`, made if it isn't there yet: a project's
    credential owner (and anything else that names a user) must be a real
    user, as live. Flushed, not committed."""
    from app.models import User

    user = db.get(User, user_id)
    if user is None:
        user = User(id=user_id, auth_subject=user_id, display_name=user_id, is_admin=admin)
        db.add(user)
        db.flush()
    return user


def write_test_original(path) -> str:
    """A small real JPEG standing in for a scan's original -- page pictures
    are cut from it on request, so it has to open as an image."""
    from PIL import Image

    Image.new("RGB", (40, 60), "white").save(path, "JPEG")
    return str(path)


def local_scans_folder(tmp_path):
    """A folder for a test's local-folder project, beside its tmp_path, not
    in it: tests use tmp_path as the data folder, and a local folder may
    not sit inside the data folder or hold it (audit #35)."""
    folder = tmp_path.parent / f"{tmp_path.name}-scans"
    folder.mkdir(exist_ok=True)
    return folder
