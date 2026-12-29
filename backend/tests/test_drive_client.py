from googleapiclient.errors import HttpError

from app.services import drive_client


class _FakeCreds:
    pass


class _FakeResp:
    def __init__(self, status):
        self.status = status
        self.reason = "Forbidden"


def test_check_api_status_reports_both_enabled_when_both_calls_succeed(monkeypatch):
    monkeypatch.setattr(drive_client, "get_shared_credentials", lambda user_id=None: _FakeCreds())
    monkeypatch.setattr(drive_client, "build", lambda *a, **k: _FakeDriveService(succeed=True))

    class _FakeVisionClient:
        def __init__(self, credentials):
            pass

        def document_text_detection(self, image, retry, timeout):
            return None

    monkeypatch.setattr("google.cloud.vision.ImageAnnotatorClient", _FakeVisionClient)

    status = drive_client.check_api_status()
    assert status["drive"] == {"enabled": True, "detail": None}
    assert status["vision"] == {"enabled": True, "detail": None}


class _FakeFilesList:
    def __init__(self, succeed, error_reason=None):
        self._succeed = succeed
        self._error_reason = error_reason

    def execute(self):
        if self._succeed:
            return {"files": []}
        content = (
            b'{"error": {"code": 403, "errors": [{"reason": "%s"}], '
            b'"message": "Google Drive API has not been used in project 123 before or it is disabled"}}'
            % self._error_reason.encode()
        )
        raise HttpError(_FakeResp(403), content)


class _FakeFiles:
    def __init__(self, succeed, error_reason=None):
        self._succeed = succeed
        self._error_reason = error_reason

    def list(self, **kwargs):
        return _FakeFilesList(self._succeed, self._error_reason)


class _FakeDriveService:
    def __init__(self, succeed, error_reason=None):
        self._succeed = succeed
        self._error_reason = error_reason

    def files(self):
        return _FakeFiles(self._succeed, self._error_reason)


def test_check_api_status_classifies_a_disabled_drive_api_from_the_http_error(monkeypatch):
    monkeypatch.setattr(drive_client, "get_shared_credentials", lambda user_id=None: _FakeCreds())
    monkeypatch.setattr(
        drive_client, "build", lambda *a, **k: _FakeDriveService(succeed=False, error_reason="accessNotConfigured")
    )

    def _boom(credentials):
        raise RuntimeError("Cloud Vision API has not been used in project 123 before or it is disabled")

    monkeypatch.setattr("google.cloud.vision.ImageAnnotatorClient", _boom)

    status = drive_client.check_api_status()
    assert status["drive"]["enabled"] is False
    assert "not enabled" in status["drive"]["detail"]
    assert status["vision"]["enabled"] is False
    assert "has not been used in project" in status["vision"]["detail"]


def test_check_api_status_reports_unconfigured_credentials_without_crashing(monkeypatch):
    def _boom(user_id=None):
        raise FileNotFoundError("no such file: /secrets/google_service_account.json")

    monkeypatch.setattr(drive_client, "get_shared_credentials", _boom)

    status = drive_client.check_api_status()
    assert status["drive"]["enabled"] is False
    assert status["vision"]["enabled"] is False
