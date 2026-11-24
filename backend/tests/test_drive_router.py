from tests.conftest import auth_headers


def test_non_admin_cannot_list_drive_folders(client, db_session):
    resp = client.get("/admin/drive/folders", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_not_configured_returns_503_not_500(client, db_session, monkeypatch):
    def _raise_not_found(*args, **kwargs):
        raise FileNotFoundError("no such file: /secrets/google_service_account.json")

    monkeypatch.setattr("app.routers.drive.DriveClient", _raise_not_found)

    resp = client.get("/admin/drive/folders", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 503
    assert "isn't configured" in resp.json()["detail"]


def test_lists_top_level_shared_folders_with_no_parent_id(client, db_session, monkeypatch):
    class FakeFolder:
        def __init__(self, id, name):
            self.id = id
            self.name = name

    class FakeClient:
        def list_folders(self, parent_id):
            assert parent_id is None
            return [FakeFolder("f1", "Family Journals")]

    monkeypatch.setattr("app.routers.drive.DriveClient", lambda user_id=None: FakeClient())

    resp = client.get("/admin/drive/folders", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    assert resp.json() == [{"id": "f1", "name": "Family Journals"}]


def test_lists_subfolders_when_parent_id_given(client, db_session, monkeypatch):
    class FakeFolder:
        def __init__(self, id, name):
            self.id = id
            self.name = name

    class FakeClient:
        def list_folders(self, parent_id):
            assert parent_id == "f1"
            return [FakeFolder("f2", "Brazil Mission")]

    monkeypatch.setattr("app.routers.drive.DriveClient", lambda user_id=None: FakeClient())

    resp = client.get("/admin/drive/folders?parent_id=f1", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    assert resp.json() == [{"id": "f2", "name": "Brazil Mission"}]
