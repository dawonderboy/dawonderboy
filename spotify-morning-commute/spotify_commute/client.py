"""Thin Spotify Web API client covering only the endpoints this CLI needs.

Verified against the current Web API reference before writing this:
- GET  /v1/search                  (type=show)      -- open to newly created apps
- GET  /v1/shows/{id}/episodes                      -- open to newly created apps
- GET  /v1/me/player/devices                        -- open to newly created apps
- POST /v1/me/player/queue                          -- Premium required; no read/clear API
- PUT  /v1/me/player/play                           -- Premium required
- POST /v1/me/player/next                           -- Premium required
None of these are in Spotify's Nov 2024 restricted set (that list covers
Recommendations, Audio Features/Analysis, Related Artists, 30s previews,
and editorial/featured playlists -- not this surface).
"""
from __future__ import annotations

from dataclasses import dataclass

import requests

from . import config


class SpotifyAPIError(Exception):
    def __init__(self, message: str, status: int | None = None, reason: str | None = None):
        super().__init__(message)
        self.status = status
        self.reason = reason


class PremiumRequiredError(SpotifyAPIError):
    pass


class NoActiveDeviceError(SpotifyAPIError):
    pass


@dataclass
class Show:
    id: str
    name: str


@dataclass
class Episode:
    uri: str
    name: str
    release_date: str


class SpotifyClient:
    def __init__(self, token_manager):
        self._tokens = token_manager
        self._session = requests.Session()

    def _request(self, method: str, path: str, *, params=None, json_body=None, retry_on_401=True):
        token = self._tokens.get_access_token()
        try:
            resp = self._session.request(
                method,
                f"{config.API_BASE}{path}",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                json=json_body,
                timeout=config.REQUEST_TIMEOUT,
            )
        except requests.RequestException as e:
            # No network at 7:45am is a normal morning, not a crash.
            raise SpotifyAPIError(f"Could not reach the Spotify API: {e}") from e

        if resp.status_code == 401 and retry_on_401:
            self._tokens.refresh()
            return self._request(method, path, params=params, json_body=json_body, retry_on_401=False)
        if resp.status_code >= 400:
            self._raise_for_error(resp)
        return resp

    @staticmethod
    def _raise_for_error(resp: requests.Response):
        reason = None
        message = resp.text
        try:
            err = resp.json().get("error", {})
            message = err.get("message", message)
            reason = err.get("reason")
        except ValueError:
            pass
        if resp.status_code == 403 and reason == "PREMIUM_REQUIRED":
            raise PremiumRequiredError(message, resp.status_code, reason)
        if resp.status_code == 404 and reason == "NO_ACTIVE_DEVICE":
            raise NoActiveDeviceError(message, resp.status_code, reason)
        raise SpotifyAPIError(f"Spotify API error {resp.status_code}: {message}", resp.status_code, reason)

    def find_show(self, name: str) -> Show:
        # No market param: with a user access token Spotify infers the
        # market from the account, which is more correct than hardcoding one.
        resp = self._request("GET", "/search", params={"q": name, "type": "show", "limit": 5})
        # Market-restricted results come back as nulls; drop them before indexing.
        items = [s for s in resp.json().get("shows", {}).get("items", []) if s]
        if not items:
            raise SpotifyAPIError(f"No Spotify show found for {name!r}")
        for item in items:
            if item["name"].strip().lower() == name.strip().lower():
                return Show(id=item["id"], name=item["name"])
        best = items[0]
        return Show(id=best["id"], name=best["name"])

    def newest_episode(self, show: Show) -> Episode:
        resp = self._request("GET", f"/shows/{show.id}/episodes", params={"limit": 10, "offset": 0})
        items = [e for e in resp.json().get("items", []) if e]
        if not items:
            raise SpotifyAPIError(f"{show.name!r} has no episodes")
        # release_date is date-only, so an hourly show like NPR News Now ties
        # across the whole page. max() keeps the first maximal element, which
        # falls back to Spotify's newest-first page order to break those ties
        # -- that fallback is the intent, not an accident.
        newest = max(items, key=lambda e: e.get("release_date", ""))
        return Episode(uri=newest["uri"], name=newest["name"], release_date=newest.get("release_date", ""))

    def devices(self) -> list:
        return self._request("GET", "/me/player/devices").json().get("devices", [])

    def resolve_device(self, wanted: str) -> str:
        """Turn a device ID or name into a device ID.

        Passing an explicit device_id to /me/player/play transfers playback
        to it, which is what makes an unattended run survive Spotify having
        no 'active' device at 7:45am.
        """
        available = self.devices()
        if not available:
            raise SpotifyAPIError(
                "Spotify reports no available devices, so --device has nothing to "
                "match. Open Spotify on the target device first."
            )

        for d in available:
            if d["id"] == wanted:
                return d["id"]

        matches = [d for d in available if d["name"].strip().lower() == wanted.strip().lower()]
        if len(matches) == 1:
            return matches[0]["id"]
        if len(matches) > 1:
            ids = ", ".join(m["id"] for m in matches)
            raise SpotifyAPIError(
                f"{wanted!r} matches {len(matches)} devices by name ({ids}). "
                f"Use the device ID instead."
            )

        listing = "\n".join(f"  {d['id']}  {d['name']}  [{d['type']}]" for d in available)
        raise SpotifyAPIError(f"No device matching {wanted!r}. Available:\n{listing}")

    def queue(self, uri: str, device_id: str | None = None) -> None:
        params = {"uri": uri}
        if device_id:
            params["device_id"] = device_id
        self._request("POST", "/me/player/queue", params=params)

    def start_playback(self, context_uri: str, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        self._request("PUT", "/me/player/play", params=params, json_body={"context_uri": context_uri})

    def next_track(self, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        self._request("POST", "/me/player/next", params=params)
