from datetime import date

from app.models import DateMarker, Notebook, Page, PageText, Project, ProjectMember, Run, Scan, User
from app.services.stitch import stitch_notebook
from tests.conftest import auth_headers

AUTH_SUBJECT = "viewer-a"


def _add_member(db, auth_subject, project_id, role):
    user = User(auth_subject=auth_subject, display_name=auth_subject)
    db.add(user)
    db.flush()
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
    db.commit()
    return user


def _add_page(db, notebook, seq, raw_json, text, status="reviewed"):
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"hash{seq}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, image_path=f"/x/p{seq}.jpg", status=status)
    db.add(page)
    db.flush()
    run = Run(page_id=page.id, engine="batch", model="test", raw_json=raw_json)
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text=text))
    db.flush()
    return page


def _add_marker(db, page, line_n, iso):
    db.add(DateMarker(page_id=page.id, line_n=line_n, date=date.fromisoformat(iso)))
    db.flush()


def test_list_entries_places_a_leading_undated_entry_first_not_at_the_end(client, db_session):
    # Reproduces the real complaint: a notebook's opening page(s), before
    # any date marker appears at all, form an undated entry (nothing to
    # infer a date from yet) -- `ORDER BY date` (NULLs last) used to sort
    # that entry to the very end, even though it's physically the start
    # of the notebook.
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Undated opening."}]}, "Undated opening.")
    p1 = _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Dated next."}]}, "Dated next.")
    _add_marker(db_session, p1, 1, "2010-03-25")
    p2 = _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "Dated last."}]}, "Dated last.")
    _add_marker(db_session, p2, 1, "2010-03-27")

    stitch_notebook(db_session, notebook)

    resp = client.get(f"/projects/{project.id}/notebooks/{notebook.id}/entries", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    texts = [e["text"] for e in resp.json()]
    assert texts == ["Undated opening.", "Dated next.", "Dated last."]


def test_list_entries_404s_on_a_notebook_from_a_different_project(client, db_session):
    project_a = Project(name="a", source_type="local", source_path_or_folder_id="/a")
    project_b = Project(name="b", source_type="local", source_path_or_folder_id="/b")
    db_session.add_all([project_a, project_b])
    db_session.flush()
    notebook_b = Notebook(project_id=project_b.id, label="nb-b", sort_key="nb-b")
    db_session.add(notebook_b)
    db_session.commit()
    _add_member(db_session, AUTH_SUBJECT, project_a.id, "viewer")

    resp = client.get(f"/projects/{project_a.id}/notebooks/{notebook_b.id}/entries", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 404


def test_list_entries_includes_page_breaks(client, db_session):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First."}]}, "First.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Second."}]}, "Second.")
    stitch_notebook(db_session, notebook)

    resp = client.get(f"/projects/{project.id}/notebooks/{notebook.id}/entries", headers=auth_headers(AUTH_SUBJECT))
    entry = resp.json()[0]
    assert entry["page_breaks"] == [{"offset": 7, "page_seq": 1}]


def test_list_entries_includes_per_page_segments_for_editing(client, db_session):
    # Each of an entry's own pages gets its own resolved text segment --
    # lets the reading screen edit one page's contribution in isolation
    # instead of the entry's combined, derived `text`.
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First."}, {"n": 2, "text": "page."}]}, "First. page.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Second page."}]}, "Second page.")
    stitch_notebook(db_session, notebook)

    resp = client.get(f"/projects/{project.id}/notebooks/{notebook.id}/entries", headers=auth_headers(AUTH_SUBJECT))
    entry = resp.json()[0]
    assert len(entry["segments"]) == 2
    assert entry["segments"][0]["page_seq"] == 0
    assert entry["segments"][0]["text"] == "First. page."
    assert entry["segments"][1]["page_seq"] == 1
    assert entry["segments"][1]["text"] == "Second page."
    assert entry["segments"][1]["start_line"] is None
    assert entry["segments"][1]["end_line"] is None


def test_entry_segments_carry_each_pages_text_version(client, db_session):
    # Sent back as base_version when the reading screen saves a segment,
    # so its edit can't overwrite a review-screen save made after it loaded.
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First."}]}, "First.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    p1 = _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Second."}]}, "Second.")
    stitch_notebook(db_session, notebook)

    resp = client.get(f"/projects/{project.id}/notebooks/{notebook.id}/entries", headers=auth_headers(AUTH_SUBJECT))
    segments = resp.json()[0]["segments"]
    assert [s["text_version"] for s in segments] == [p0.text.version, p1.text.version]
    assert p0.text.version and p0.text.version != p1.text.version
