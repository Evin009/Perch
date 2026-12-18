import pytest
from google.auth.exceptions import RefreshError, TransportError

from perch import auth


class FakeCreds:
    def __init__(self, valid=False, expired=True, refresh_token="r", refresh_fails=False):
        self.valid = valid
        self.expired = expired
        self.refresh_token = refresh_token
        self.refresh_fails = refresh_fails

    def refresh(self, request):
        if self.refresh_fails:
            raise RefreshError("invalid_grant")
        self.valid = True

    def to_json(self):
        return "{}"


def patch_token(monkeypatch, creds):
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", lambda *a, **k: creds)


def test_valid_token_is_used(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("{}")
    creds = FakeCreds(valid=True, expired=False)
    patch_token(monkeypatch, creds)
    assert auth.get_credentials(False, tmp_path / "c.json", token) is creds


def test_expired_token_refreshes_and_saves(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    patch_token(monkeypatch, FakeCreds())
    auth.get_credentials(False, tmp_path / "c.json", token)
    assert token.read_text() == "{}"
    assert oct(token.stat().st_mode & 0o777) == "0o600"


def test_dead_refresh_token_in_daemon_raises_and_removes_token(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    patch_token(monkeypatch, FakeCreds(refresh_fails=True))
    with pytest.raises(auth.AuthRequired):
        auth.get_credentials(False, tmp_path / "c.json", token)
    assert not token.exists()


def test_dead_refresh_token_interactive_logs_in_again(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    patch_token(monkeypatch, FakeCreds(refresh_fails=True))
    fresh = FakeCreds(valid=True, expired=False)
    monkeypatch.setattr(auth, "_login", lambda *a: fresh)
    assert auth.get_credentials(True, tmp_path / "c.json", token) is fresh
    assert token.exists()


def test_missing_client_file_gives_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="Desktop app"):
        auth.get_credentials(True, tmp_path / "missing.json", tmp_path / "token.json")


def temporary_failure(request):
    # What google-auth raises after a 503 from the token endpoint.
    raise RefreshError("<html>503 Service Unavailable</html>", retryable=True)


def test_temporary_refresh_failure_keeps_token_and_is_a_network_error(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    creds = FakeCreds()
    creds.refresh = temporary_failure
    patch_token(monkeypatch, creds)
    with pytest.raises(TransportError, match="503"):
        auth.get_credentials(False, tmp_path / "c.json", token)
    assert token.read_text() == "old"


def test_google_invalid_grant_response_removes_token(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    creds = FakeCreds()

    def refresh(request):
        body = {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
        raise RefreshError("invalid_grant: Token has been expired or revoked.", body)

    creds.refresh = refresh
    patch_token(monkeypatch, creds)
    with pytest.raises(auth.AuthRequired):
        auth.get_credentials(False, tmp_path / "c.json", token)
    assert not token.exists()


def test_failed_login_after_temporary_failure_keeps_token(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    token.write_text("old")
    creds = FakeCreds()
    creds.refresh = temporary_failure
    patch_token(monkeypatch, creds)

    def login(*a):
        raise OSError("login cancelled")

    monkeypatch.setattr(auth, "_login", login)
    with pytest.raises(OSError, match="login cancelled"):
        auth.get_credentials(True, tmp_path / "c.json", token)
    assert token.read_text() == "old"
