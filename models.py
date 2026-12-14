"""Pure immutable data models, Result types, and functional helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Callable, Generic, TypeVar

T = TypeVar("T")
U = TypeVar("U")


@dataclass(frozen=True)
class Ok(Generic[T]):
    value: T

    def is_ok(self) -> bool:
        return True

    def map(self, fn: Callable[[T], U]) -> Result[U]:
        return Ok(fn(self.value))

    def unwrap_or(self, _default: T) -> T:
        return self.value


@dataclass(frozen=True)
class Err:
    error: str

    def is_ok(self) -> bool:
        return False

    def map(self, _fn: Callable) -> Err:
        return self

    def unwrap_or(self, default: T) -> T:
        return default


Result = Ok[T] | Err


@dataclass(frozen=True)
class Theme:
    text: str = "#eafff8"
    subtext: str = "#9fc9bd"
    main: str = "#02040a"
    sidebar: str = "#02040a"
    player: str = "#02040a"
    card: str = "#0c1a24"
    shadow: str = "#000000"
    selected_row: str = "#b8ffe8"
    button: str = "#4dffc3"
    button_active: str = "#8a7dff"
    button_disabled: str = "#2a4a44"
    tab_active: str = "#0f2a30"
    notification: str = "#4fd8ff"
    notification_error: str = "#ff4f7a"
    misc: str = "#1d3a3a"


@dataclass(frozen=True)
class Track:
    uri: str
    name: str
    artists: str
    album: str = ""
    duration_ms: int = 0
    image_url: str = ""


@dataclass(frozen=True)
class Playlist:
    uri: str
    name: str
    owner: str
    kind: str = "playlist"  # "liked", "playlist", "album"
    image_url: str = ""
    total_tracks: int = 0


@dataclass(frozen=True)
class PlaybackState:
    is_playing: bool = False
    track: Track | None = None
    position_ms: int = 0
    volume: int = 40
    shuffle: bool = False
    repeat: str = "off"
    connected: bool = False
    context_uri: str = ""
    context_name: str = ""


@dataclass(frozen=True)
class LoopRange:
    a_ms: int | None = None
    b_ms: int | None = None
    enabled: bool = False


@dataclass(frozen=True)
class AppState:
    playback: PlaybackState = field(default_factory=PlaybackState)
    loop: LoopRange = field(default_factory=LoopRange)
    playlists: tuple[Playlist, ...] = ()
    current_tracks: tuple[Track, ...] = ()
    queue: tuple[Track, ...] = ()
    recently_played: tuple[Track, ...] = ()


def normalize_hex(raw: str, fallback: str) -> str:
    cleaned = raw.strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return f"#{cleaned.lower()}"
    return fallback


def parse_color_ini(content: str) -> Theme:
    """Pure parser for Spicetify color.ini [Base] section."""
    defaults = Theme()
    values: dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.split(";", 1)[0].split("#", 1)[0].strip()
        if not stripped or stripped.startswith("[") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        values[k.strip().lower()] = v.strip()

    return Theme(
        text=normalize_hex(values.get("text", ""), defaults.text),
        subtext=normalize_hex(values.get("subtext", ""), defaults.subtext),
        main=normalize_hex(values.get("main", ""), defaults.main),
        sidebar=normalize_hex(values.get("sidebar", ""), defaults.sidebar),
        player=normalize_hex(values.get("player", ""), defaults.player),
        card=normalize_hex(values.get("card", ""), defaults.card),
        shadow=normalize_hex(values.get("shadow", ""), defaults.shadow),
        selected_row=normalize_hex(values.get("selected-row", ""), defaults.selected_row),
        button=normalize_hex(values.get("button", ""), defaults.button),
        button_active=normalize_hex(values.get("button-active", ""), defaults.button_active),
        button_disabled=normalize_hex(values.get("button-disabled", ""), defaults.button_disabled),
        tab_active=normalize_hex(values.get("tab-active", ""), defaults.tab_active),
        notification=normalize_hex(values.get("notification", ""), defaults.notification),
        notification_error=normalize_hex(
            values.get("notification-error", ""), defaults.notification_error
        ),
        misc=normalize_hex(values.get("misc", ""), defaults.misc),
    )


def normalize_spotify_uri(text: str) -> str:
    """Convert open.spotify.com URLs into spotify:<type>:<id> URIs."""
    cleaned = text.strip()
    match = re.match(
        r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?"
        r"(track|album|playlist|episode|show|artist)/([A-Za-z0-9]+)",
        cleaned,
    )
    if match:
        return f"spotify:{match.group(1)}:{match.group(2)}"
    return cleaned


def format_ms(ms: int) -> str:
    total_sec = max(0, int(ms // 1000))
    return f"{total_sec // 60}:{total_sec % 60:02d}"


def should_loop_seek(playback: PlaybackState, loop: LoopRange) -> int | None:
    """Pure decision: return target seek position (a_ms) if LoopyLoop should jump back."""
    if not loop.enabled or loop.a_ms is None or loop.b_ms is None:
        return None
    if loop.b_ms <= loop.a_ms + 250:
        return None
    if not playback.is_playing:
        return None
    if playback.position_ms >= loop.b_ms:
        return loop.a_ms
    return None
