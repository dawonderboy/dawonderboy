"""Authorization Code with PKCE against Spotify's Accounts service.

One-time browser consent against a localhost redirect, then the refresh
token is persisted to disk (outside the repo, see config.CONFIG_DIR) so
later runs never need a browser again.

Every failure path here raises AuthError (or a subclass) so the CLI can
print a plain-language message instead of a traceback.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser

import requests

from . import config


class AuthError(Exception):
    pass


class InvalidGrantError(AuthError):
    """The refresh token was revoked or expired; full re-consent is needed."""


def _new_code_verifier() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode("ascii")


def _challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _post_token(data: dict) -> dict:
    """POST to /api/token, converting every transport and HTTP failure to AuthError."""
    try:
        resp = requests.post(
            f"{config.ACCOUNTS_BASE}/api/token", data=data, timeout=config.REQUEST_TIMEOUT
        )
    except requests.RequestException as e:
        raise AuthError(f"Could not reach the Spotify accounts service: {e}") from e

    if resp.status_code >= 400:
        error = description = ""
        try:
            body = resp.json()
            error = body.get("error", "")
            description = body.get("error_description", "")
        except ValueError:
            description = resp.text[:200]
        detail = f"{error}: {description}".strip(": ")
        if error == "invalid_grant":
            raise InvalidGrantError(detail or "invalid_grant")
        raise AuthError(f"Spotify rejected the token request ({resp.status_code}) {detail}".strip())

    try:
        return resp.json()
    except ValueError as e:
        raise AuthError("Spotify returned a malformed token response.") from e


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        query = urllib.parse.urlparse(self.path).query
        self.server.auth_params = urllib.parse.parse_qs(query)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            b"<html><body>Authorized. You can close this tab and return to the terminal.</body></html>"
        )

    def log_message(self, *_args):
        pass  # keep stdout clean


def _wait_for_redirect(port: int, timeout: int) -> dict:
    try:
        server = http.server.HTTPServer(("127.0.0.1", port), _CallbackHandler)
    except OSError as e:
        raise AuthError(
            f"Could not listen on 127.0.0.1:{port} for the Spotify redirect ({e}). "
            f"Something else is probably using that port -- free it, or set "
            f"SPOTIFY_REDIRECT_URI to a different port and update the app's "
            f"redirect URI in the Spotify dashboard to match."
        ) from e

    server.timeout = timeout
    server.auth_params = None
    try:
        server.handle_request()
    finally:
        server.server_close()

    if server.auth_params is None:
        raise AuthError(
            f"Timed out after {timeout}s waiting for the Spotify redirect. "
            f"Run the command again and complete the browser approval."
        )
    return server.auth_params


def _run_authorization(client_id: str) -> dict:
    redirect_uri = config.REDIRECT_URI
    port = urllib.parse.urlparse(redirect_uri).port or config.REDIRECT_PORT

    verifier = _new_code_verifier()
    state = secrets.token_urlsafe(16)
    auth_url = f"{config.ACCOUNTS_BASE}/authorize?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "code_challenge_method": "S256",
        "code_challenge": _challenge_for(verifier),
        "scope": config.SCOPES,
        "state": state,
    })

    box: dict = {}

    def listen():
        # Record the failure rather than letting it die silently in the
        # thread -- otherwise the main thread misreports it as a state mismatch.
        try:
            box["params"] = _wait_for_redirect(port, timeout=180)
        except Exception as e:  # noqa: BLE001 - re-raised on the main thread below
            box["error"] = e

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()

    print("Opening your browser for one-time Spotify authorization...")
    print(f"If it doesn't open automatically, visit:\n{auth_url}")
    webbrowser.open(auth_url)
    listener.join()

    if "error" in box:
        raise box["error"]

    params = box.get("params") or {}
    if "error" in params:
        raise AuthError(f"Spotify denied authorization: {params['error'][0]}")
    if params.get("state", [None])[0] != state:
        raise AuthError("OAuth state mismatch on the redirect; aborting.")
    code = params.get("code", [None])[0]
    if not code:
        raise AuthError("No authorization code in the Spotify redirect.")

    return _post_token({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    })


def _load() -> dict | None:
    """Return stored tokens, or None if absent, unreadable, corrupt, or incomplete."""
    if not config.TOKEN_PATH.exists():
        return None
    try:
        tokens = json.loads(config.TOKEN_PATH.read_text())
    except (ValueError, OSError):
        # A truncated or unreadable token file should send us back through
        # consent, not wedge every future run.
        return None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        return None
    return tokens


def _save(tokens: dict) -> None:
    """Write atomically so an interrupted run can't leave a half-written file."""
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = config.TOKEN_PATH.with_name(config.TOKEN_PATH.name + ".tmp")
    tmp.write_text(json.dumps(tokens))
    tmp.chmod(0o600)
    os.replace(tmp, config.TOKEN_PATH)


def _store(raw: dict, previous_refresh_token: str | None = None) -> dict:
    # Spotify doesn't always rotate the refresh token on refresh; keep the
    # old one if a new one wasn't issued.
    tokens = {
        "access_token": raw["access_token"],
        "refresh_token": raw.get("refresh_token", previous_refresh_token),
        "expires_at": time.time() + raw.get("expires_in", 3600) - 60,
    }
    _save(tokens)
    return tokens


class TokenManager:
    def __init__(self, client_id: str):
        if not client_id:
            raise AuthError(
                "SPOTIFY_CLIENT_ID is not set. Create an app in the Spotify "
                "developer dashboard and export SPOTIFY_CLIENT_ID before running "
                "(see README.md)."
            )
        self.client_id = client_id

    def get_access_token(self) -> str:
        tokens = _load()
        if tokens is None:
            tokens = _store(_run_authorization(self.client_id))
        elif tokens.get("expires_at", 0) <= time.time():
            tokens = self.refresh()
        return tokens["access_token"]

    def refresh(self) -> dict:
        """Refresh silently. Falls back to browser consent only if the refresh token is gone or rejected."""
        tokens = _load()
        if tokens is None or not tokens.get("refresh_token"):
            return _store(_run_authorization(self.client_id))
        try:
            raw = _post_token({
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": self.client_id,
            })
        except InvalidGrantError:
            print("Stored Spotify authorization is no longer valid; re-authorizing.")
            return _store(_run_authorization(self.client_id))
        return _store(raw, previous_refresh_token=tokens["refresh_token"])
