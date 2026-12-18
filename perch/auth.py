"""Gmail OAuth (Desktop app client, gmail.readonly).

Token lifecycle:
- First run: browser login, token.json saved (mode 600).
- Access tokens last ~1 hour; the refresh token renews them silently.
- While the Google Cloud app is in "Testing" status, the refresh token itself
  dies after 7 days. Refresh then fails with RefreshError (invalid_grant).
  Interactive runs re-open the browser. The daemon cannot open a browser, so
  it raises AuthRequired and waits for you to run `python -m perch auth`.
"""

import os
from pathlib import Path

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from perch import config


class AuthRequired(Exception):
    """No usable token. A person has to log in again."""


def _save(creds: Credentials, token_path: Path) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json())
    os.chmod(token_path, 0o600)  # only your user can read it


def _login(credentials_path: Path, scopes: list[str]) -> Credentials:
    if not credentials_path.exists():
        raise FileNotFoundError(
            f"OAuth client file not found at {credentials_path}. "
            "Download it from Google Cloud Console (OAuth client, type Desktop app)."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), scopes)
    return flow.run_local_server(port=0)


def get_credentials(
    interactive: bool,
    credentials_path: Path = config.CREDENTIALS_PATH,
    token_path: Path = config.TOKEN_PATH,
    scopes: list[str] = config.SCOPES,
) -> Credentials:
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save(creds, token_path)
            return creds
        except RefreshError as e:
            if str(e.args[0] if e.args else "").startswith("invalid_grant"):
                # Most likely the 7 day Testing-mode expiry. Token is dead; drop it.
                token_path.unlink(missing_ok=True)
            elif not interactive:
                # E.g. a 5xx from Google. The token may still be good, so keep it
                # and let the daemon back off like any other network error.
                raise TransportError(f"token refresh failed: {e}") from e

    if not interactive:
        raise AuthRequired("Gmail token missing or expired. Run: python -m perch auth")

    creds = _login(credentials_path, scopes)
    _save(creds, token_path)
    return creds
