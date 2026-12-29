from sqlalchemy import create_engine, update
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

settings = get_settings()

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args)

if settings.database_url.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        # Without this, a write that can't immediately acquire the lock
        # raises "database is locked" right away instead of waiting --
        # fine with a single process, but multiple gunicorn worker
        # processes (see docker-compose.yml) each have their own
        # connection pool hitting the same SQLite file, which makes
        # that contention meaningfully more likely under real load.
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def lock_for_writing(db: Session, column, *row_ids) -> None:
    """Takes SQLite's one write lock now, before the reads that follow, so
    they see what any other request or process just committed and stay
    true until this commit -- the way to make an "is it already there?" or
    "is one already running?" check hold against two at the same instant
    (a double-click; audit #26). A write that changes nothing: `column`
    (any column of the rows' table, e.g. `Page.seq`) is set to itself on
    the rows with these ids. A SELECT alone takes no lock; any write does,
    even one that matches nothing. (Stitch gets it by deleting first.)"""
    model = column.class_
    db.execute(update(model).where(model.id.in_(row_ids)).values({column.key: column}).execution_options(synchronize_session=False))


def rollback_quietly(db: Session, log, what: str) -> None:
    """Makes the session usable again after a failure. A rollback that
    itself fails (the connection is gone) is logged, not raised: the caller
    is already handling an error, and the next try starts afresh."""
    try:
        db.rollback()
    except Exception:
        log.exception("rolling back %s failed", what)
