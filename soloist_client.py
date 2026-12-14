"""Defensive, functional-style wrapper around Spotify Soloist CLI and process lifecycle."""

from __future__ import annotations

import datetime
import json
import os
import re
import signal
import subprocess
import time
from typing import Any

from models import Err, Ok, PlaybackState, Result, Track

SOLOIST_BIN = os.path.expanduser("~/.local/bin/soloist")
SOLOIST_DATA_DIR = os.path.expanduser("~/.local/share/soloist")
DEVICE_NAME = "light_spotify_app"


def parse_soloist_build_date(version_text: str) -> datetime.date | None:
    """Extract (YYYYMMDD) build date from `soloist -V` output."""
    match = re.search(r"\((\d{8})\)", version_text)
    if not match:
        return None
    try:
        return datetime.datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def soloist_days_remaining(
    build_date: datetime.date, today: datetime.date | None = None
) -> int:
    ref = today or datetime.date.today()
    return 90 - (ref - build_date).days


def check_soloist_expiry() -> int | None:
    if not os.path.isfile(SOLOIST_BIN):
        return None
    try:
        res = subprocess.run(
            [SOLOIST_BIN, "-V"], capture_output=True, text=True, timeout=3
        )
        if res.returncode != 0:
            return None
        bdate = parse_soloist_build_date(res.stdout)
        return soloist_days_remaining(bdate) if bdate else None
    except (OSError, subprocess.SubprocessError):
        return None


def has_soloist_api_key(data_dir: str = SOLOIST_DATA_DIR) -> bool:
    api_key_file = os.path.join(data_dir, "credentials", "api_key")
    if os.path.isfile(api_key_file) and os.path.getsize(api_key_file) > 0:
        return True
    if not os.path.isdir(data_dir):
        return False
    return any("api" in name.lower() or "key" in name.lower() for name in os.listdir(data_dir))


def save_soloist_api_key(api_key: str, data_dir: str = SOLOIST_DATA_DIR) -> Result[None]:
    cleaned = api_key.strip()
    if not cleaned:
        return Err("API key cannot be empty.")
    if not os.path.isfile(SOLOIST_BIN):
        return Err(f"Soloist binary not found at {SOLOIST_BIN}")
    try:
        res = subprocess.run(
            [SOLOIST_BIN, "setup-api-key", "--data-dir", data_dir],
            input=cleaned + "\n",
            text=True,
            capture_output=True,
            timeout=10,
        )
        if res.returncode != 0:
            return Err((res.stderr or res.stdout or "Failed to save API key").strip())
        return Ok(None)
    except (OSError, subprocess.SubprocessError) as exc:
        return Err(str(exc))


def _decode_track(raw: dict[str, Any]) -> Track | None:
    if not isinstance(raw, dict):
        return None
    track_obj = raw.get("track") or raw.get("item") or raw
    if not isinstance(track_obj, dict):
        return None

    # Soloist 2.0 schema puts metadata under item.decorations
    dec = track_obj.get("decorations")
    if isinstance(dec, dict):
        uri = str(track_obj.get("uri") or "").strip()
        name = str((dec.get("identity") or {}).get("name") or "").strip()
        creators = dec.get("creators") or []
        artists = ", ".join(
            str(((c.get("entity") or {}).get("decorations") or {}).get("identity", {}).get("name") or "")
            for c in creators
            if isinstance(c, dict)
        )
        album = str(
            (((dec.get("parent") or {}).get("entity") or {}).get("decorations") or {})
            .get("identity", {})
            .get("name")
            or ""
        )
        covers = (dec.get("visual_identity") or {}).get("cover") or []
        image_url = ""
        for preferred in ("large", "default", "xlarge", "small"):
            match = next(
                (str(c.get("url") or "") for c in covers if isinstance(c, dict) and c.get("size") == preferred),
                "",
            )
            if match:
                image_url = match
                break
        if not image_url and covers and isinstance(covers[0], dict):
            image_url = str(covers[0].get("url") or "")
        duration_ms = int((dec.get("playback") or {}).get("duration_ms") or 0)
        return Track(
            uri=uri,
            name=name or uri,
            artists=artists or "Unknown artist",
            album=album,
            duration_ms=max(0, duration_ms),
            image_url=image_url,
        )

    name = str(track_obj.get("name") or "").strip()
    uri = str(track_obj.get("uri") or raw.get("uri") or "").strip()
    if not name and not uri:
        return None

    artists_raw = track_obj.get("artists") or raw.get("artists") or []
    if isinstance(artists_raw, list):
        artists = ", ".join(
            str(a.get("name", "")) if isinstance(a, dict) else str(a)
            for a in artists_raw
            if a
        )
    else:
        artists = str(artists_raw)

    album_raw = track_obj.get("album") or raw.get("album") or {}
    if isinstance(album_raw, dict):
        album = str(album_raw.get("name") or "")
        images = album_raw.get("images") or []
        image_url = str(images[0].get("url") or "") if images and isinstance(images[0], dict) else ""
    else:
        album = str(album_raw)
        image_url = str(track_obj.get("image_url") or raw.get("image_url") or "")

    duration_ms = int(track_obj.get("duration_ms") or raw.get("duration_ms") or 0)
    return Track(
        uri=uri,
        name=name or uri,
        artists=artists or "Unknown artist",
        album=album,
        duration_ms=max(0, duration_ms),
        image_url=image_url,
    )


def decode_now_json(raw_json: str) -> Result[PlaybackState]:
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return Err(f"Invalid JSON from soloist: {exc}")
    if not isinstance(data, dict):
        return Err("Unexpected JSON payload from soloist")

    track = _decode_track(data)
    status = str(data.get("status") or "").lower()
    is_playing = status == "playing" or bool(data.get("is_playing") or data.get("playing"))

    pos_obj = data.get("position")
    if isinstance(pos_obj, dict):
        anchor_ms = int(pos_obj.get("position_ms") or 0)
        ts_ms = int(pos_obj.get("timestamp_ms") or 0)
        speed = float(pos_obj.get("speed") or 0)
        if is_playing and ts_ms > 0 and speed > 0:
            elapsed = max(0, int(time.time() * 1000) - ts_ms)
            pos_ms = anchor_ms + int(elapsed * speed)
        else:
            pos_ms = anchor_ms
    else:
        pos_ms = int(data.get("position_ms") or data.get("progress_ms") or 0)

    if track and track.duration_ms > 0:
        pos_ms = min(pos_ms, track.duration_ms)

    vol_raw = data.get("volume")
    volume = int(vol_raw) if isinstance(vol_raw, (int, float)) else 40
    opts = data.get("options") if isinstance(data.get("options"), dict) else {}
    shuffle = bool(opts.get("shuffle") or data.get("shuffle") or data.get("shuffle_state"))
    repeat = str(opts.get("repeat") or data.get("repeat") or data.get("repeat_state") or "off")

    return Ok(
        PlaybackState(
            is_playing=is_playing,
            track=track,
            position_ms=max(0, pos_ms),
            volume=max(0, min(100, volume)),
            shuffle=shuffle,
            repeat=repeat,
            connected=True,
        )
    )


def stop_running_soloist(data_dir: str = SOLOIST_DATA_DIR) -> bool:
    """Stop any running soloist daemon via its pid file."""
    pid_file = os.path.join(data_dir, "soloist.pid")
    if not os.path.isfile(pid_file):
        return False
    try:
        with open(pid_file, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


class SoloistProcess:
    """Owns or attaches to the soloist process group and supports clean teardown."""

    def __init__(self, data_dir: str = SOLOIST_DATA_DIR, device_name: str = DEVICE_NAME) -> None:
        self.data_dir = data_dir
        self.device_name = device_name
        self._proc: subprocess.Popen[str] | None = None

    def is_running(self) -> bool:
        if self._proc and self._proc.poll() is None:
            return True
        return self.ctl(["status"], timeout=1.5).is_ok()

    def start(self) -> Result[None]:
        if not os.path.isfile(SOLOIST_BIN):
            return Err(f"Soloist binary missing at {SOLOIST_BIN}")
        if self.is_running():
            return Ok(None)
        cmd = [
            SOLOIST_BIN,
            "-n",
            self.device_name,
            "-D",
            self.data_dir,
            "-w",
            "127.0.0.1:0",
            "-z",
            "200",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            return Ok(None)
        except OSError as exc:
            return Err(str(exc))

    def poll_exit_error(self) -> str | None:
        if not self._proc:
            return None
        code = self._proc.poll()
        if code is None:
            return None
        stderr = ""
        if self._proc.stderr:
            try:
                stderr = self._proc.stderr.read().strip()
            except OSError:
                stderr = ""
        return stderr or f"Soloist exited with code {code}"

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(self._proc.pid, signal.SIGTERM)
                self._proc.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                try:
                    os.killpg(self._proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            finally:
                self._proc = None
            return
        self._proc = None
        stop_running_soloist(self.data_dir)

    def ctl(self, args: list[str], timeout: float = 4.0) -> Result[str]:
        try:
            res = subprocess.run(
                [SOLOIST_BIN, "ctl", "-D", self.data_dir, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if res.returncode != 0:
                return Err((res.stderr or res.stdout or "ctl command failed").strip())
            return Ok(res.stdout)
        except (OSError, subprocess.SubprocessError) as exc:
            return Err(str(exc))

    def fetch_now(self) -> Result[PlaybackState]:
        res = self.ctl(["now", "--json"], timeout=2.5)
        if not res.is_ok():
            return res  # type: ignore[return-value]
        return decode_now_json(res.value)  # type: ignore[union-attr]

    def fetch_queue(self, limit: int = 12) -> Result[tuple[Track, ...]]:
        res = self.ctl(["queue", str(limit)], timeout=2.5)
        if not res.is_ok():
            return res  # type: ignore[return-value]
        tracks: list[Track] = []
        for line in res.value.splitlines():  # type: ignore[union-attr]
            cleaned = line.strip()
            if not cleaned or cleaned.lower().startswith("queue"):
                continue
            # Handle lines like "1. Track Name - Artist (spotify:track:...)" or plain text
            uri_match = ""
            if "spotify:track:" in cleaned:
                idx = cleaned.find("spotify:track:")
                uri_match = cleaned[idx:].split()[0].rstrip(")")
                cleaned = cleaned[:idx].strip().rstrip("(").strip()
            parts = cleaned.split(" - ", 1)
            title = parts[0].lstrip("0123456789. ").strip()
            for tag in ("[autoplay]", "[queue]", "[context]"):
                if title.lower().startswith(tag):
                    title = title[len(tag) :].strip()
            artist = parts[1].strip() if len(parts) > 1 else ""
            if title:
                tracks.append(Track(uri=uri_match, name=title, artists=artist))
        return Ok(tuple(tracks))
