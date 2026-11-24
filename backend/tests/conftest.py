import os
import tempfile

import pytest
from sqlalchemy import create_engine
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
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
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
