"""Authorization Code with PKCE against Spotify's Accounts service.

One-time browser consent against a localhost redirect, then the refresh
token is persisted to disk (outside the repo, see config.CONFIG_DIR) so
later runs never need a browser again.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.parse
import webbrowser

import requests

from . import config


class AuthError(Exception):
    pass


def _new_code_verifier() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode("ascii")


def _challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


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
    server = http.server.HTTPServer(("127.0.0.1", port), _CallbackHandler)
    server.timeout = timeout
    server.auth_params = None
    server.handle_request()
    server.server_close()
    if server.auth_params is None:
        raise AuthError("Timed out waiting for the Spotify redirect. Try again.")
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

    params_box: dict = {}

    def listen():
        params_box["params"] = _wait_for_redirect(port, timeout=180)

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()

    print("Opening your browser for one-time Spotify authorization...")
    print(f"If it doesn't open automatically, visit:\n{auth_url}")
    webbrowser.open(auth_url)
    listener.join()

    params = params_box.get("params") or {}
    if "error" in params:
        raise AuthError(f"Spotify denied authorization: {params['error'][0]}")
    if params.get("state", [None])[0] != state:
        raise AuthError("OAuth state mismatch on the redirect; aborting.")
    code = params.get("code", [None])[0]
    if not code:
        raise AuthError("No authorization code in the Spotify redirect.")

    token_resp = requests.post(
        f"{config.ACCOUNTS_BASE}/api/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        },
        timeout=config.REQUEST_TIMEOUT,
    )
    token_resp.raise_for_status()
    return token_resp.json()


def _refresh(client_id: str, refresh_token: str) -> dict:
    resp = requests.post(
        f"{config.ACCOUNTS_BASE}/api/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
        timeout=config.REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _load() -> dict | None:
    if not config.TOKEN_PATH.exists():
        return None
    return json.loads(config.TOKEN_PATH.read_text())


def _save(tokens: dict) -> None:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    config.TOKEN_PATH.write_text(json.dumps(tokens))
    config.TOKEN_PATH.chmod(0o600)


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
        elif tokens["expires_at"] <= time.time():
            tokens = self.refresh()
        return tokens["access_token"]

    def refresh(self) -> dict:
        """Refresh silently; re-run the browser flow only if there's no refresh token to use."""
        tokens = _load()
        if tokens is None or not tokens.get("refresh_token"):
            return _store(_run_authorization(self.client_id))
        raw = _refresh(self.client_id, tokens["refresh_token"])
        return _store(raw, previous_refresh_token=tokens["refresh_token"])
