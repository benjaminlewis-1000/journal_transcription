import pytest

from app.models import ActivitySession, Project, ProjectMember
from tests.conftest import add_user, auth_headers


@pytest.fixture(autouse=True)
def _projects(db_session):
    """The projects the heartbeats below are for."""
    for project_id in ("p1", "p2"):
        db_session.add(Project(id=project_id, name=project_id, source_type="local", source_path_or_folder_id="/x"))
    db_session.commit()


def test_heartbeat_with_a_project_id_creates_a_session(client, db_session):
    add_user(db_session, "mom", admin=False)
    db_session.add(ProjectMember(project_id="p1", user_id="mom", role="viewer"))
    db_session.commit()

    resp = client.post("/activity/heartbeat", json={"project_id": "p1"}, headers=auth_headers("mom"))
    assert resp.status_code == 200

    session = db_session.query(ActivitySession).one()
    assert session.project_id == "p1"


def test_a_heartbeat_for_a_project_that_isnt_there_records_nothing(client, db_session):
    """A tab left open on a deleted project. It used to be recorded
    against any id, and the database now refuses that (audit #28)."""
    resp = client.post("/activity/heartbeat", json={"project_id": "gone"}, headers=auth_headers("root", "journal-admins"))

    assert resp.status_code == 404
    assert db_session.query(ActivitySession).count() == 0


def test_a_heartbeat_for_someone_elses_project_records_nothing(client, db_session):
    """Not a member: their time isn't counted in that project's usage."""
    add_user(db_session, "mom", admin=False)
    db_session.add(ProjectMember(project_id="p2", user_id="mom", role="editor"))
    db_session.commit()

    resp = client.post("/activity/heartbeat", json={"project_id": "p1"}, headers=auth_headers("mom"))

    assert resp.status_code == 403
    assert db_session.query(ActivitySession).count() == 0


def test_a_heartbeat_for_another_admins_project_records_nothing(client, db_session):
    owner = add_user(db_session, "owner")
    db_session.add(Project(id="theirs", name="Theirs", source_type="local", source_path_or_folder_id="/t",
                           credential_owner_id=owner.id))
    db_session.commit()

    other = auth_headers("other-admin", "journal-admins")
    assert client.post("/activity/heartbeat", json={"project_id": "theirs"}, headers=other).status_code == 403
    assert client.post("/activity/heartbeat", json={"project_id": "theirs"}, headers=auth_headers("owner", "journal-admins")).status_code == 200
    assert [s.project_id for s in db_session.query(ActivitySession).all()] == ["theirs"]


def test_heartbeat_with_no_project_id_tracks_admin_tasks(client, db_session):
    """None means time spent on admin tasks (Admin panel / Settings),
    not inside any specific project -- it should still create a
    trackable session, not be dropped.
    """
    resp = client.post("/activity/heartbeat", json={"project_id": None}, headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200

    session = db_session.query(ActivitySession).one()
    assert session.project_id is None


def test_heartbeat_omitting_project_id_entirely_also_tracks_admin_tasks(client, db_session):
    resp = client.post("/activity/heartbeat", json={}, headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    assert db_session.query(ActivitySession).one().project_id is None


def test_admin_task_sessions_and_project_sessions_are_tracked_separately(client, db_session):
    """A within-the-idle-gap heartbeat extends the matching session, not
    a different one -- admin-task time (project_id=None) and a specific
    project's time must not bleed into each other even for the same user.
    """
    headers = auth_headers("root", "journal-admins")
    client.post("/activity/heartbeat", json={"project_id": "p1"}, headers=headers)
    client.post("/activity/heartbeat", json={"project_id": None}, headers=headers)

    sessions = db_session.query(ActivitySession).all()
    assert len(sessions) == 2
    assert {s.project_id for s in sessions} == {"p1", None}


def test_multiple_heartbeats_on_the_same_project_extend_one_session_not_several(client, db_session):
    """Simulates several tabs/devices open on the same project -- every
    heartbeat should collapse into the one most recent session, not
    create a new one per tab.
    """
    headers = auth_headers("root", "journal-admins")
    for _ in range(5):
        client.post("/activity/heartbeat", json={"project_id": "p1"}, headers=headers)

    assert db_session.query(ActivitySession).count() == 1


def test_switching_projects_closes_the_old_session_instead_of_overlapping_it(client, db_session, monkeypatch):
    """The actual fix for double-counting: a heartbeat for a *different*
    project than the most recent one must close that prior session where
    it stood, not let both sessions keep ticking in parallel for the same
    stretch of real time (e.g. two tabs open on two different projects).
    """
    from datetime import datetime

    import app.routers.activity as activity_module

    times = iter(
        [
            datetime(2026, 1, 1, 10, 0, 0),
            datetime(2026, 1, 1, 10, 0, 30),
            datetime(2026, 1, 1, 10, 1, 0),
        ]
    )

    class FakeDateTime:
        @staticmethod
        def utcnow():
            return next(times)

    monkeypatch.setattr(activity_module, "datetime", FakeDateTime)
    headers = auth_headers("root", "journal-admins")

    client.post("/activity/heartbeat", json={"project_id": "p1"}, headers=headers)
    client.post("/activity/heartbeat", json={"project_id": "p2"}, headers=headers)  # switched tabs
    client.post("/activity/heartbeat", json={"project_id": "p2"}, headers=headers)  # still on p2

    sessions = db_session.query(ActivitySession).order_by(ActivitySession.started_at).all()
    assert len(sessions) == 2
    p1_session = next(s for s in sessions if s.project_id == "p1")
    p2_session = next(s for s in sessions if s.project_id == "p2")

    # p1's session is frozen at its single heartbeat -- never extended into p2's time.
    assert p1_session.started_at == p1_session.last_seen_at == datetime(2026, 1, 1, 10, 0, 0)
    assert p2_session.started_at == datetime(2026, 1, 1, 10, 0, 30)
    assert p2_session.last_seen_at == datetime(2026, 1, 1, 10, 1, 0)

    total_seconds = sum((s.last_seen_at - s.started_at).total_seconds() for s in sessions)
    assert total_seconds <= 60  # real elapsed time across all three heartbeats


def test_usage_report_includes_admin_task_rows_with_null_project_id(client, db_session):
    from datetime import datetime

    from app.models import User

    user = User(auth_subject="root", display_name="root", is_admin=True)
    db_session.add(user)
    db_session.flush()
    db_session.add(
        ActivitySession(
            user_id=user.id,
            project_id=None,
            started_at=datetime(2026, 1, 1, 10, 0, 0),
            last_seen_at=datetime(2026, 1, 1, 10, 1, 0),
        )
    )
    db_session.commit()

    resp = client.get("/admin/usage", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    rows = [r for r in resp.json() if r["user_id"] == user.id]
    assert len(rows) == 1
    assert rows[0]["project_id"] is None
