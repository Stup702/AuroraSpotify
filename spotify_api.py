"""Pure-stdlib Spotify Web API client with PKCE OAuth and disk image caching."""

from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from models import Err, Ok, Playlist, Result, Track

CONFIG_DIR = os.path.expanduser("~/.config/light_spotify_app")
CACHE_DIR = os.path.expanduser("~/.cache/light_spotify_app/images")
AUTH_FILE = os.path.join(CONFIG_DIR, "spotify_auth.json")
REDIRECT_URI = "http://127.0.0.1:8989/login"
SCOPES = " ".join(
    [
        "user-library-read",
        "user-library-modify",
        "playlist-read-private",
        "playlist-read-collaborative",
        "playlist-modify-public",
        "playlist-modify-private",
        "user-read-recently-played",
        "user-top-read",
        "user-read-playback-state",
        "user-modify-playback-state",
    ]
)


def load_auth_config() -> dict[str, Any]:
    if not os.path.isfile(AUTH_FILE):
        return {}
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_auth_config(data: dict[str, Any]) -> Result[None]:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(AUTH_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.chmod(AUTH_FILE, 0o600)
        return Ok(None)
    except OSError as exc:
        return Err(str(exc))


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _http_form_post(url: str, params: dict[str, str]) -> Result[dict[str, Any]]:
    body = urlencode(params).encode("utf-8")
    req = Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=12) as resp:
            return Ok(json.loads(resp.read().decode("utf-8")))
    except HTTPError as exc:
        return Err(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}")
    except (URLError, json.JSONDecodeError, OSError) as exc:
        return Err(str(exc))


def start_pkce_login(client_id: str) -> Result[tuple[str, threading.Event, dict[str, str]]]:
    """Start local callback server on 127.0.0.1:8989 and return (auth_url, done_event, state_box)."""
    cleaned_id = client_id.strip()
    if not cleaned_id:
        return Err("Client ID is empty.")

    verifier, challenge = _pkce_pair()
    oauth_state = secrets.token_urlsafe(16)
    done = threading.Event()
    result_box: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/login":
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            if "error" in qs:
                result_box["error"] = qs["error"][0]
            elif qs.get("state", [""])[0] != oauth_state:
                result_box["error"] = "OAuth state mismatch"
            elif "code" in qs:
                result_box["code"] = qs["code"][0]
            else:
                result_box["error"] = "Missing authorization code"

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = (
                "<h2>Light Spotify authenticated! You can close this tab.</h2>"
                if "code" in result_box
                else f"<h2>Authentication failed: {result_box.get('error', 'unknown')}</h2>"
            )
            self.wfile.write(msg.encode("utf-8"))
            done.set()

    try:
        server = HTTPServer(("127.0.0.1", 8989), CallbackHandler)
    except OSError as exc:
        return Err(f"Port 8989 busy: {exc}")

    def serve() -> None:
        server.timeout = 180
        while not done.is_set():
            server.handle_request()
        server.server_close()

    threading.Thread(target=serve, daemon=True).start()

    auth_url = "https://accounts.spotify.com/authorize?" + urlencode(
        {
            "client_id": cleaned_id,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "scope": SCOPES,
            "state": oauth_state,
        }
    )
    result_box["verifier"] = verifier
    result_box["client_id"] = cleaned_id
    return Ok((auth_url, done, result_box))


def finish_pkce_login(result_box: dict[str, str]) -> Result[dict[str, Any]]:
    if "error" in result_box:
        return Err(result_box["error"])
    code = result_box.get("code", "")
    if not code:
        return Err("Timed out waiting for Spotify login.")

    token_res = _http_form_post(
        "https://accounts.spotify.com/api/token",
        {
            "client_id": result_box["client_id"],
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": result_box["verifier"],
        },
    )
    if not token_res.is_ok():
        return token_res
    payload = token_res.value  # type: ignore[union-attr]
    auth_data = {
        "client_id": result_box["client_id"],
        "access_token": payload.get("access_token", ""),
        "refresh_token": payload.get("refresh_token", ""),
        "expires_at": time.time() + int(payload.get("expires_in", 3600)) - 60,
    }
    save_res = save_auth_config(auth_data)
    if not save_res.is_ok():
        return save_res  # type: ignore[return-value]
    return Ok(auth_data)


class SpotifyWebClient:
    """Thread-safe Spotify Web API client with automatic token refresh."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._auth = load_auth_config()

    def is_authenticated(self) -> bool:
        return bool(self._auth.get("client_id") and self._auth.get("refresh_token"))

    def reload(self) -> None:
        with self._lock:
            self._auth = load_auth_config()

    def _ensure_token(self) -> Result[str]:
        with self._lock:
            if not self._auth.get("refresh_token"):
                return Err("Not logged into Spotify Web API")
            if time.time() < float(self._auth.get("expires_at", 0)):
                tok = str(self._auth.get("access_token") or "")
                if tok:
                    return Ok(tok)

            res = _http_form_post(
                "https://accounts.spotify.com/api/token",
                {
                    "client_id": self._auth["client_id"],
                    "grant_type": "refresh_token",
                    "refresh_token": self._auth["refresh_token"],
                },
            )
            if not res.is_ok():
                return res  # type: ignore[return-value]
            payload = res.value  # type: ignore[union-attr]
            self._auth["access_token"] = payload.get("access_token", "")
            if payload.get("refresh_token"):
                self._auth["refresh_token"] = payload["refresh_token"]
            self._auth["expires_at"] = time.time() + int(payload.get("expires_in", 3600)) - 60
            save_auth_config(self._auth)
            return Ok(str(self._auth["access_token"]))

    def _request_json(
        self, method: str, path_or_url: str, body: dict[str, Any] | None = None
    ) -> Result[Any]:
        tok_res = self._ensure_token()
        if not tok_res.is_ok():
            return tok_res  # type: ignore[return-value]
        url = (
            path_or_url
            if path_or_url.startswith("https://")
            else f"https://api.spotify.com/v1{path_or_url}"
        )
        data_bytes = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {tok_res.value}"}  # type: ignore[union-attr]
        if data_bytes is not None:
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urlopen(req, timeout=12) as resp:
                raw = resp.read().decode("utf-8").strip()
                return Ok(json.loads(raw) if raw else None)
        except HTTPError as exc:
            return Err(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}")
        except (URLError, json.JSONDecodeError, OSError) as exc:
            return Err(str(exc))

    def _get_json(self, path_or_url: str) -> Result[dict[str, Any]]:
        res = self._request_json("GET", path_or_url)
        if not res.is_ok():
            return res  # type: ignore[return-value]
        if not isinstance(res.value, dict):  # type: ignore[union-attr]
            return Err("Unexpected JSON response")
        return res  # type: ignore[return-value]

    def is_track_liked(self, track_uri: str) -> Result[bool]:
        res = self._request_json("GET", f"/me/library/contains?uris={track_uri}")
        if not res.is_ok():
            tid = track_uri.split(":")[-1]
            res = self._request_json("GET", f"/me/tracks/contains?ids={tid}")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        vals = res.value  # type: ignore[union-attr]
        return Ok(bool(isinstance(vals, list) and vals and vals[0]))

    def like_track(self, track_uri: str) -> Result[None]:
        res = self._request_json("PUT", f"/me/library?uris={track_uri}")
        if not res.is_ok():
            tid = track_uri.split(":")[-1]
            res = self._request_json("PUT", "/me/tracks", {"ids": [tid]})
        return Ok(None) if res.is_ok() else res  # type: ignore[return-value]

    def unlike_track(self, track_uri: str) -> Result[None]:
        res = self._request_json("DELETE", f"/me/library?uris={track_uri}")
        if not res.is_ok():
            tid = track_uri.split(":")[-1]
            res = self._request_json("DELETE", "/me/tracks", {"ids": [tid]})
        return Ok(None) if res.is_ok() else res  # type: ignore[return-value]

    def add_to_playlist(self, playlist_uri: str, track_uri: str) -> Result[None]:
        pid = playlist_uri.split(":")[-1]
        res = self._request_json("POST", f"/playlists/{pid}/items", {"uris": [track_uri]})
        if not res.is_ok():
            res = self._request_json("POST", f"/playlists/{pid}/tracks", {"uris": [track_uri]})
        return Ok(None) if res.is_ok() else res  # type: ignore[return-value]

    def play_context(
        self,
        context_uri: str = "",
        offset_uri: str = "",
        uris: list[str] | None = None,
    ) -> Result[None]:
        body: dict[str, Any] = {}
        if context_uri:
            body["context_uri"] = context_uri
            if offset_uri:
                body["offset"] = {"uri": offset_uri}
        elif uris:
            body["uris"] = uris
        else:
            return Err("No context_uri or uris provided")
        res = self._request_json("PUT", "/me/player/play", body)
        return Ok(None) if res.is_ok() else res  # type: ignore[return-value]

    def get_library_playlists(self) -> Result[tuple[Playlist, ...]]:
        playlists: list[Playlist] = [
            Playlist(
                uri="spotify:collection:tracks",
                name="Liked Songs",
                owner="You",
                kind="liked",
                total_tracks=0,
            )
        ]
        next_url: str | None = "/me/playlists?limit=50"
        while next_url and len(playlists) < 200:
            res = self._get_json(next_url)
            if not res.is_ok():
                return res  # type: ignore[return-value]
            data = res.value  # type: ignore[union-attr]
            for item in data.get("items") or []:
                if not isinstance(item, dict):
                    continue
                imgs = item.get("images") or []
                img = str(imgs[0].get("url") or "") if imgs and isinstance(imgs[0], dict) else ""
                owner = str((item.get("owner") or {}).get("display_name") or "Spotify")
                total = int(((item.get("items") or item.get("tracks") or {}).get("total")) or 0)
                playlists.append(
                    Playlist(
                        uri=str(item.get("uri") or ""),
                        name=str(item.get("name") or "Untitled"),
                        owner=owner,
                        kind="playlist",
                        image_url=img,
                        total_tracks=total,
                    )
                )
            next_url = data.get("next")
        return Ok(tuple(playlists))

    def get_liked_songs(self, limit: int = 50, offset: int = 0) -> Result[tuple[Track, ...]]:
        res = self._get_json(f"/me/tracks?limit={limit}&offset={offset}")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        return Ok(_parse_track_items(res.value.get("items") or []))  # type: ignore[union-attr]

    def get_liked_songs_page(
        self, next_url: str | None = None, limit: int = 50
    ) -> Result[tuple[tuple[Track, ...], str | None, int]]:
        res = self._get_json(next_url or f"/me/tracks?limit={limit}&offset=0")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        data = res.value  # type: ignore[union-attr]
        total = int(data.get("total") or 0)
        return Ok((_parse_track_items(data.get("items") or []), data.get("next"), total))

    def get_playlist_tracks(
        self, playlist_uri: str, limit: int = 100
    ) -> Result[tuple[Track, ...]]:
        pid = playlist_uri.split(":")[-1]
        tracks: list[Track] = []
        next_url: str | None = f"/playlists/{pid}/items?limit={limit}"
        while next_url and len(tracks) < 1000:
            res = self._get_json(next_url)
            if not res.is_ok() and not tracks:
                res = self._get_json(f"/playlists/{pid}/tracks?limit={limit}")
            if not res.is_ok():
                return Ok(tuple(tracks)) if tracks else res  # type: ignore[return-value]
            data = res.value  # type: ignore[union-attr]
            tracks.extend(_parse_track_items(data.get("items") or []))
            next_url = data.get("next")
        return Ok(tuple(tracks))

    def get_album_tracks(self, album_uri: str) -> Result[tuple[Track, ...]]:
        aid = album_uri.split(":")[-1]
        res = self._get_json(f"/albums/{aid}")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        album = res.value  # type: ignore[union-attr]
        album_name = str(album.get("name") or "")
        imgs = album.get("images") or []
        img = str(imgs[0].get("url") or "") if imgs and isinstance(imgs[0], dict) else ""
        items = (album.get("tracks") or {}).get("items") or []
        tracks: list[Track] = []
        for t in items:
            if not isinstance(t, dict):
                continue
            artists = ", ".join(str(a.get("name") or "") for a in (t.get("artists") or []))
            tracks.append(
                Track(
                    uri=str(t.get("uri") or ""),
                    name=str(t.get("name") or ""),
                    artists=artists,
                    album=album_name,
                    duration_ms=int(t.get("duration_ms") or 0),
                    image_url=img,
                )
            )
        return Ok(tuple(tracks))

    def get_recently_played(self, limit: int = 16) -> Result[tuple[Track, ...]]:
        fetch_limit = min(50, max(limit * 2, 30))
        res = self._get_json(f"/me/player/recently-played?limit={fetch_limit}")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        tracks = _parse_track_items(res.value.get("items") or [])  # type: ignore[union-attr]
        seen: set[str] = set()
        unique: list[Track] = []
        for t in tracks:
            key = t.uri or f"{t.name}|{t.artists}"
            if key not in seen:
                seen.add(key)
                unique.append(t)
            if len(unique) >= limit:
                break
        return Ok(tuple(unique))

    def search(self, query: str) -> Result[tuple[tuple[Track, ...], tuple[Playlist, ...]]]:
        q = urlencode({"q": query, "type": "track,playlist,album", "limit": 10})
        res = self._get_json(f"/search?{q}")
        if not res.is_ok():
            return res  # type: ignore[return-value]
        data = res.value  # type: ignore[union-attr]
        tracks = _parse_raw_tracks((data.get("tracks") or {}).get("items") or [])
        collections: list[Playlist] = []
        for item in (data.get("playlists") or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            imgs = item.get("images") or []
            img = str(imgs[0].get("url") or "") if imgs and isinstance(imgs[0], dict) else ""
            owner = str((item.get("owner") or {}).get("display_name") or "Spotify")
            collections.append(
                Playlist(
                    uri=str(item.get("uri") or ""),
                    name=str(item.get("name") or ""),
                    owner=owner,
                    kind="playlist",
                    image_url=img,
                    total_tracks=int((item.get("tracks") or {}).get("total") or 0),
                )
            )
        for item in (data.get("albums") or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            imgs = item.get("images") or []
            img = str(imgs[0].get("url") or "") if imgs and isinstance(imgs[0], dict) else ""
            artists = ", ".join(str(a.get("name") or "") for a in (item.get("artists") or []))
            collections.append(
                Playlist(
                    uri=str(item.get("uri") or ""),
                    name=str(item.get("name") or ""),
                    owner=artists or "Album",
                    kind="album",
                    image_url=img,
                    total_tracks=int(item.get("total_tracks") or 0),
                )
            )
        return Ok((tracks, tuple(collections)))


def _parse_track_items(items: list[Any]) -> tuple[Track, ...]:
    raw_tracks = [
        (item.get("item") or item.get("track"))
        for item in items
        if isinstance(item, dict) and (item.get("item") or item.get("track"))
    ]
    return _parse_raw_tracks(raw_tracks)


def _parse_raw_tracks(items: list[Any]) -> tuple[Track, ...]:
    out: list[Track] = []
    for t in items:
        if not isinstance(t, dict):
            continue
        artists = ", ".join(str(a.get("name") or "") for a in (t.get("artists") or []))
        album = t.get("album") or {}
        album_name = str(album.get("name") or "") if isinstance(album, dict) else ""
        imgs = album.get("images") or [] if isinstance(album, dict) else []
        img = str(imgs[0].get("url") or "") if imgs and isinstance(imgs[0], dict) else ""
        out.append(
            Track(
                uri=str(t.get("uri") or ""),
                name=str(t.get("name") or ""),
                artists=artists,
                album=album_name,
                duration_ms=int(t.get("duration_ms") or 0),
                image_url=img,
            )
        )
    return tuple(out)


def fetch_cached_image(url: str) -> Result[bytes]:
    if not url:
        return Err("Empty image URL")
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    path = os.path.join(CACHE_DIR, key)
    if os.path.isfile(path):
        try:
            with open(path, "rb") as f:
                return Ok(f.read())
        except OSError:
            pass
    try:
        with urlopen(Request(url), timeout=8) as resp:
            data = resp.read()
        with open(path, "wb") as f:
            f.write(data)
        return Ok(data)
    except (URLError, OSError) as exc:
        return Err(str(exc))
