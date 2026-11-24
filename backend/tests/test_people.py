from app.models import Entry, Mention, Notebook, Person, Project, ProjectMember, User
from tests.conftest import auth_headers


def _setup(db):
    project = Project(name="Mission", source_type="local", source_path_or_folder_id="/a")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    entry = Entry(notebook_id=notebook.id, date=None, date_source="inferred", text="met Danni today")
    db.add(entry)
    db.flush()

    user = User(auth_subject="ben", display_name="ben")
    db.add(user)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role="editor"))
    db.commit()
    return project, entry


def test_create_person(client, db_session):
    project, _ = _setup(db_session)
    resp = client.post(
        f"/projects/{project.id}/people",
        json={"canonical_name": "Danni", "role": "companion"},
        headers=auth_headers("ben"),
    )
    assert resp.status_code == 200
    person = db_session.query(Person).filter_by(project_id=project.id).one()
    assert person.canonical_name == "Danni"


def test_merge_moves_mentions_and_deletes_the_duplicate(client, db_session):
    project, entry = _setup(db_session)
    keep = Person(project_id=project.id, canonical_name="Danni")
    drop = Person(project_id=project.id, canonical_name="Dani")  # name-variant duplicate
    db_session.add_all([keep, drop])
    db_session.flush()

    mention = Mention(person_id=drop.id, entry_id=entry.id, page_id="irrelevant-for-this-test", surface_form="Dani")
    db_session.add(mention)
    db_session.commit()

    resp = client.post(
        f"/projects/{project.id}/people/{keep.id}/merge/{drop.id}",
        headers=auth_headers("ben"),
    )
    assert resp.status_code == 200

    db_session.refresh(mention)
    assert mention.person_id == keep.id
    assert db_session.get(Person, drop.id) is None


def test_merge_404s_if_either_person_is_in_a_different_project(client, db_session):
    project, _ = _setup(db_session)
    other_project = Project(name="Other", source_type="local", source_path_or_folder_id="/b")
    db_session.add(other_project)
    db_session.flush()

    keep = Person(project_id=project.id, canonical_name="Danni")
    foreign = Person(project_id=other_project.id, canonical_name="Someone Else")
    db_session.add_all([keep, foreign])
    db_session.commit()

    resp = client.post(
        f"/projects/{project.id}/people/{keep.id}/merge/{foreign.id}",
        headers=auth_headers("ben"),
    )
    assert resp.status_code == 404
