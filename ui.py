"""GTK3 3-column Aurora UI with animated hero gradient and LoopyLoop."""

from __future__ import annotations

from dataclasses import replace
import datetime
import json
import math
import os
import random
import threading
import time
import webbrowser

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from aurora_wave import AuroraWaveBackdrop  # noqa: E402
from models import (  # noqa: E402
    LoopRange,
    PlaybackState,
    Playlist,
    Theme,
    Track,
    format_ms,
    normalize_spotify_uri,
    should_loop_seek,
)
from mpris import MprisService  # noqa: E402
from soloist_client import (  # noqa: E402
    DEVICE_NAME,
    SoloistProcess,
    check_soloist_expiry,
    has_soloist_api_key,
    save_soloist_api_key,
    stream_ws_events,
)
from spotify_api import (  # noqa: E402
    CACHE_DIR,
    CONFIG_DIR,
    SpotifyWebClient,
    fetch_cached_image,
    finish_pkce_login,
    load_auth_config,
    start_pkce_login,
)

PINNED_FILE = os.path.join(CONFIG_DIR, "pinned.json")
PINNED_TRACKS_FILE = os.path.join(CONFIG_DIR, "pinned_tracks.json")
RECENT_PLS_FILE = os.path.join(CONFIG_DIR, "recent_playlists.json")
PREFS_FILE = os.path.join(CONFIG_DIR, "prefs.json")
LIKED_CACHE_FILE = os.path.join(os.path.dirname(CACHE_DIR), "liked_songs.json")


def load_prefs() -> dict[str, object]:
    if not os.path.isfile(PREFS_FILE):
        return {}
    try:
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_prefs(prefs: dict[str, object]) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(PREFS_FILE, "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=2)
    except OSError:
        pass


def load_liked_cache() -> tuple[tuple[Track, ...], int]:
    if not os.path.isfile(LIKED_CACHE_FILE):
        return ((), 0)
    try:
        with open(LIKED_CACHE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return ((), 0)
        tracks = tuple(
            Track(
                uri=str(t.get("uri") or ""),
                name=str(t.get("name") or ""),
                artists=str(t.get("artists") or ""),
                album=str(t.get("album") or ""),
                duration_ms=int(t.get("duration_ms") or 0),
                image_url=str(t.get("image_url") or ""),
            )
            for t in (raw.get("tracks") or [])
            if isinstance(t, dict) and t.get("uri")
        )
        return (tracks, int(raw.get("total") or len(tracks)))
    except (OSError, json.JSONDecodeError, ValueError):
        return ((), 0)


def save_liked_cache(tracks: tuple[Track, ...], total: int) -> None:
    try:
        os.makedirs(os.path.dirname(LIKED_CACHE_FILE), exist_ok=True)
        with open(LIKED_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "total": total,
                    "tracks": [
                        {
                            "uri": t.uri,
                            "name": t.name,
                            "artists": t.artists,
                            "album": t.album,
                            "duration_ms": t.duration_ms,
                            "image_url": t.image_url,
                        }
                        for t in tracks
                    ],
                },
                f,
            )
    except OSError:
        pass
ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
LIKED_ART_PATH = os.path.join(ASSETS_DIR, "liked.png")
DISCOVER_ART_PATH = os.path.join(ASSETS_DIR, "discover_weekly.png")


def _collection_art(pl: Playlist) -> str:
    if pl.image_url:
        return pl.image_url
    if pl.kind == "liked" and os.path.isfile(LIKED_ART_PATH):
        return LIKED_ART_PATH
    if pl.kind == "pinned" and "discover" in pl.name.lower() and os.path.isfile(DISCOVER_ART_PATH):
        return DISCOVER_ART_PATH
    return ""


def current_iso_week() -> str:
    iso = datetime.date.today().isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load_pinned_tracks(uri: str) -> tuple[Track, ...]:
    if not os.path.isfile(PINNED_TRACKS_FILE):
        return ()
    try:
        with open(PINNED_TRACKS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        entry = raw.get(uri) if isinstance(raw, dict) else None
        if not isinstance(entry, dict) or entry.get("week") != current_iso_week():
            return ()
        return tuple(
            Track(
                uri=str(t.get("uri") or ""),
                name=str(t.get("name") or ""),
                artists=str(t.get("artists") or ""),
                album=str(t.get("album") or ""),
                duration_ms=int(t.get("duration_ms") or 0),
                image_url=str(t.get("image_url") or ""),
            )
            for t in (entry.get("tracks") or [])
            if isinstance(t, dict) and t.get("name")
        )
    except (OSError, json.JSONDecodeError, ValueError):
        return ()


def save_pinned_tracks(uri: str, tracks: tuple[Track, ...]) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        raw: dict[str, object] = {}
        if os.path.isfile(PINNED_TRACKS_FILE):
            with open(PINNED_TRACKS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    raw = loaded
        raw[uri] = {
            "week": current_iso_week(),
            "tracks": [
                {
                    "uri": t.uri,
                    "name": t.name,
                    "artists": t.artists,
                    "album": t.album,
                    "duration_ms": t.duration_ms,
                    "image_url": t.image_url,
                }
                for t in tracks
            ],
        }
        with open(PINNED_TRACKS_FILE, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2)
    except (OSError, json.JSONDecodeError):
        pass


def load_recent_playlist_order() -> dict[str, float]:
    if not os.path.isfile(RECENT_PLS_FILE):
        return {}
    try:
        with open(RECENT_PLS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return {str(k): float(v) for k, v in raw.items()}
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return {}


def save_recent_playlist_order(order: dict[str, float]) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(RECENT_PLS_FILE, "w", encoding="utf-8") as f:
            json.dump(order, f)
    except OSError:
        pass


def load_pinned() -> tuple[Playlist, ...]:
    if not os.path.isfile(PINNED_FILE):
        return ()
    try:
        with open(PINNED_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return ()
        return tuple(
            Playlist(
                uri=str(item.get("uri") or ""),
                name=str(item.get("name") or "Pinned"),
                owner="Pinned",
                kind="pinned",
                image_url=str(item.get("image_url") or ""),
            )
            for item in raw
            if isinstance(item, dict) and item.get("uri")
        )
    except (OSError, json.JSONDecodeError):
        return ()


def save_pinned(items: tuple[Playlist, ...]) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(PINNED_FILE, "w", encoding="utf-8") as f:
            json.dump(
                [{"name": p.name, "uri": p.uri, "image_url": p.image_url} for p in items],
                f,
                indent=2,
            )
    except OSError:
        pass


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (0.3, 1.0, 0.76)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def build_css(t: Theme) -> str:
    return f"""
    window {{
        background-color: {t.main};
        color: {t.text};
        font-size: 14px;
    }}
    .root-bg {{
        background-color: transparent;
        color: {t.text};
        font-size: 14px;
    }}
    .panel {{
        background-color: rgba(2, 4, 10, 0.56);
        border: 1px solid {t.misc};
        border-radius: 12px;
        padding: 14px;
    }}
    .player-bar {{
        background-color: rgba(2, 4, 10, 0.68);
        border-top: 1px solid {t.misc};
        padding: 8px 12px;
    }}
    .card-btn {{
        background-image: none;
        box-shadow: none;
        background-color: rgba(12, 26, 36, 0.64);
        color: {t.text};
        border: 1px solid {t.misc};
        border-radius: 8px;
        padding: 10px 12px;
    }}
    .card-btn:hover {{
        background-image: none;
        background-color: {t.tab_active};
        border-color: {t.button};
    }}
    .pill-btn {{
        background-image: none;
        box-shadow: none;
        background-color: {t.card};
        color: {t.subtext};
        border: 1px solid {t.misc};
        border-radius: 14px;
        padding: 4px 12px;
    }}
    button.pill-active {{
        background-image: none;
        box-shadow: none;
        background-color: {t.tab_active};
        color: {t.button};
        border: 1px solid {t.button};
    }}
    button.accent-btn {{
        background-image: none;
        box-shadow: none;
        background-color: {t.button};
        color: {t.main};
        font-weight: bold;
        border-radius: 18px;
        padding: 6px 14px;
        border: none;
    }}
    button.accent-btn:hover {{
        background-image: none;
        background-color: {t.selected_row};
    }}
    button.loop-active {{
        background-image: none;
        box-shadow: none;
        background-color: {t.button_active};
        color: {t.text};
        font-weight: bold;
        border-radius: 6px;
        border: 1px solid {t.button_active};
    }}
    entry {{
        background-image: none;
        box-shadow: none;
        background-color: {t.card};
        color: {t.text};
        border: 1px solid {t.misc};
        border-radius: 16px;
        padding: 6px 12px;
    }}
    entry:focus {{
        border-color: {t.button};
    }}
    button {{
        background-image: none;
        box-shadow: none;
        background-color: {t.card};
        color: {t.text};
        border: 1px solid {t.misc};
        border-radius: 6px;
    }}
    button:hover {{
        background-image: none;
        background-color: {t.tab_active};
    }}
    button.compact-btn {{
        padding: 2px 6px;
        min-height: 24px;
        min-width: 24px;
        font-size: 12px;
    }}
    .subtext {{
        color: {t.subtext};
        font-size: 12.5px;
    }}
    .playing-title {{
        color: {t.button};
        font-weight: bold;
    }}
    .section-title {{
        color: {t.text};
        font-weight: bold;
        font-size: 17px;
    }}
    .home-card-title {{
        font-weight: bold;
        font-size: 14px;
    }}
    list, row {{
        background-color: transparent;
        color: {t.text};
    }}
    row:selected {{
        background-color: {t.tab_active};
        color: {t.selected_row};
    }}
    scale trough {{
        background-color: {t.misc};
        border-radius: 4px;
        min-height: 5px;
    }}
    scale highlight {{
        background-color: {t.button};
        border-radius: 4px;
    }}
    scale slider {{
        background-color: {t.text};
        border-radius: 7px;
        min-width: 12px;
        min-height: 12px;
    }}
    """


class AuroraHeroLabel(Gtk.DrawingArea):
    """Animated linear-gradient hero title matching Spicetify Aurora."""

    def __init__(self, text: str, theme: Theme, font_size: int = 30) -> None:
        super().__init__()
        self._text = text
        self._font_size = font_size
        self._phase = 0.0
        self._c1 = _hex_to_rgb(theme.button_active)  # #8a7dff violet
        self._c2 = _hex_to_rgb(theme.notification)   # #4fd8ff sky
        self._c3 = _hex_to_rgb(theme.button)         # #4dffc3 aurora mint
        self.set_size_request(-1, font_size + 22)
        self.connect("draw", self._on_draw)
        self._timer_id = GLib.timeout_add(100, self._tick)

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.queue_draw()

    def stop(self) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def _tick(self) -> bool:
        top = self.get_toplevel()
        active = isinstance(top, Gtk.Window) and top.is_active()
        if self.get_mapped() and active:
            self._phase = (self._phase + 0.06) % (2.0 * math.pi)
            self.queue_draw()
        return True

    def _on_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = self.get_allocation()
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription(f"Sans Bold {self._font_size}")
        layout.set_font_description(desc)
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_width(max(100, alloc.width - 8) * Pango.SCALE)
        layout.set_text(self._text, -1)

        _, logical = layout.get_pixel_extents()
        y_off = max(0, (alloc.height - logical.height) // 2)

        shift = (math.sin(self._phase) + 1.0) * 0.5
        pat = cairo.LinearGradient(-alloc.width * 0.3 + shift * alloc.width * 0.6, 0, alloc.width * 1.1, 0)
        pat.add_color_stop_rgb(0.0, *self._c1)
        pat.add_color_stop_rgb(0.5, *self._c2)
        pat.add_color_stop_rgb(1.0, *self._c3)

        cr.move_to(2, y_off)
        PangoCairo.layout_path(cr, layout)
        cr.set_source(pat)
        cr.fill()
        return False


def _pixbuf_from_bytes(data: bytes, size: int) -> GdkPixbuf.Pixbuf | None:
    try:
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
        if pb:
            return pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
    except Exception:
        return None
    return None


class LightSpotifyApp(Gtk.Window):
    def __init__(self, theme: Theme) -> None:
        super().__init__(title="Light Spotify — Aurora")
        self.theme = theme
        self.set_default_size(1320, 840)
        self.set_border_width(0)
        self.get_style_context().add_class("root-bg")

        self.soloist = SoloistProcess()
        self.web = SpotifyWebClient()
        self.running = True

        self.playback = PlaybackState()
        self.loop = LoopRange()
        self.playlists: tuple[Playlist, ...] = ()
        self.pinned: tuple[Playlist, ...] = load_pinned()
        self.recent_pl_order: dict[str, float] = load_recent_playlist_order()
        self.recently_played: tuple[Track, ...] = ()
        self.current_collection_tracks: tuple[Track, ...] = ()
        self.current_collection: Playlist | None = None
        self.library_filter = "all"
        self._detach_headless = False
        self._last_queue_key: tuple[tuple[str, str], ...] = ()
        self._current_track_liked = False
        self._checked_liked_uri = ""
        self._suppress_ui_updates = False
        self._active_menu: Gtk.Menu | None = None
        self._col_render_limit = 200
        self._last_recent_refresh = 0.0
        self._pixbuf_cache: dict[tuple[str, int], GdkPixbuf.Pixbuf] = {}
        self._stop_event = threading.Event()
        self._pos_anchor_ms = 0
        self._pos_ts_ms = 0
        self._pos_speed = 0.0
        self._last_queue_track_uri = ""
        self._last_playing_ctx = ("", "")
        self._local_liked_playing = False
        self._prefs = load_prefs()

        self._last_loop_seek_ts = 0.0
        self._ignore_seek = False
        self._ignore_vol = False
        self._vol_timer: int | None = None
        self._current_art_url = ""

        self._apply_css()
        self._build_ui()
        self._render_library()
        self.connect("delete-event", self._on_close)
        self.connect("key-press-event", self._on_key_press)

        self.mpris = MprisService(
            on_ctl=self._ctl_async,
            on_raise=self.present,
            on_quit=self._on_close,
        )
        self.mpris.start()

        if not has_soloist_api_key():
            self._open_setup_dialog(initial=True)

        start_res = self.soloist.start()
        if not start_res.is_ok():
            self.now_title.set_text("Soloist missing")
            self.now_artist.set_text(start_res.error)  # type: ignore[union-attr]

        threading.Thread(target=self._ws_loop, daemon=True).start()
        GLib.timeout_add(350, self._on_progress_tick)
        threading.Thread(target=self._check_expiry_async, daemon=True).start()
        if self.web.is_authenticated():
            self._refresh_library_async()

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(build_css(self.theme).encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self) -> None:
        overlay = Gtk.Overlay()
        self.add(overlay)

        self.backdrop = AuroraWaveBackdrop(self.theme)
        self.backdrop.enabled = bool(self._prefs.get("aurora_enabled", True))
        overlay.add(self.backdrop)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(8)
        overlay.add_overlay(root)

        # --- Top Bar ---
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.pack_start(top, False, False, 0)

        home_btn = Gtk.Button()
        home_btn.set_image(Gtk.Image.new_from_icon_name("go-home-symbolic", Gtk.IconSize.BUTTON))
        home_btn.set_label(" Home")
        home_btn.set_always_show_image(True)
        home_btn.connect("clicked", lambda *_: self._show_home())
        top.pack_start(home_btn, False, False, 0)

        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("What do you want to play? (search or paste Spotify link/URI)")
        self.search_entry.connect("activate", self._on_search)
        top.pack_start(self.search_entry, True, True, 0)

        search_btn = Gtk.Button()
        search_btn.set_image(
            Gtk.Image.new_from_icon_name("system-search-symbolic", Gtk.IconSize.BUTTON)
        )
        search_btn.set_tooltip_text("Search")
        search_btn.connect("clicked", self._on_search)
        top.pack_start(search_btn, False, False, 0)

        search_play_btn = Gtk.Button()
        search_play_btn.set_image(
            Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.BUTTON)
        )
        search_play_btn.set_label(" Play")
        search_play_btn.set_always_show_image(True)
        search_play_btn.set_tooltip_text("Play pasted link/URI or top search result")
        search_play_btn.connect("clicked", self._on_search_and_play)
        top.pack_start(search_play_btn, False, False, 0)

        web_btn = Gtk.Button()
        web_btn.set_image(
            Gtk.Image.new_from_icon_name("web-browser-symbolic", Gtk.IconSize.BUTTON)
        )
        web_btn.set_label(" Web")
        web_btn.set_always_show_image(True)
        web_btn.set_tooltip_text("Open current track (or open.spotify.com) in browser")
        web_btn.connect("clicked", self._on_open_web)
        top.pack_start(web_btn, False, False, 0)

        setup_btn = Gtk.Button()
        setup_btn.set_image(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.BUTTON))
        setup_btn.set_label(" Setup")
        setup_btn.set_always_show_image(True)
        setup_btn.connect("clicked", lambda *_: self._open_setup_dialog(initial=False))
        top.pack_end(setup_btn, False, False, 0)

        self.aurora_btn = Gtk.Button(label="Aurora")
        if self.backdrop.enabled:
            self.aurora_btn.get_style_context().add_class("pill-active")
        self.aurora_btn.set_tooltip_text("Toggle animated Aurora dark-glass backdrop")
        self.aurora_btn.connect("clicked", self._on_toggle_aurora)
        top.pack_end(self.aurora_btn, False, False, 0)

        headless_btn = Gtk.Button(label="Headless")
        headless_btn.set_tooltip_text(
            "Drop UI (~130 MB freed) and keep Soloist (~93 MB) running for phone control"
        )
        headless_btn.connect("clicked", self._on_switch_headless)
        top.pack_end(headless_btn, False, False, 0)

        # --- 3-Column Body ---
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.pack_start(body, True, True, 0)

        # Left Sidebar: Your Library
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left.set_size_request(315, -1)
        left.get_style_context().add_class("panel")
        body.pack_start(left, False, False, 0)

        lib_hdr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        left.pack_start(lib_hdr_box, False, False, 0)
        lib_hdr = Gtk.Label(label="Your Library")
        lib_hdr.set_xalign(0)
        lib_hdr.get_style_context().add_class("section-title")
        lib_hdr_box.pack_start(lib_hdr, True, True, 0)

        pin_btn = Gtk.Button(label="+ Pin")
        pin_btn.set_tooltip_text("Pin a Spotify link/URI (e.g. Discover Weekly) for 1-click play")
        pin_btn.connect("clicked", self._on_pin_dialog)
        lib_hdr_box.pack_end(pin_btn, False, False, 0)

        pills = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        left.pack_start(pills, False, False, 0)
        self.pill_all = self._make_pill("All", "all", pills, active=True)
        self.pill_pl = self._make_pill("Playlists", "playlists", pills)
        self.pill_mfy = self._make_pill("Made For You", "made", pills)

        self.lib_filter_entry = Gtk.Entry()
        self.lib_filter_entry.set_placeholder_text("Filter library...")
        self.lib_filter_entry.connect("changed", lambda *_: self._render_library())
        left.pack_start(self.lib_filter_entry, False, False, 0)

        lib_scroll = Gtk.ScrolledWindow()
        lib_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left.pack_start(lib_scroll, True, True, 0)

        self.lib_list = Gtk.ListBox()
        self.lib_list.connect("row-activated", self._on_library_activated)
        self.lib_list.connect("button-press-event", self._on_library_button_press)
        lib_scroll.add(self.lib_list)

        # Center Panel: Stack (Home / Playlist / Search)
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        center.get_style_context().add_class("panel")
        body.pack_start(center, True, True, 0)

        self.center_stack = Gtk.Stack()
        center.pack_start(self.center_stack, True, True, 0)

        self._build_home_view()
        self._build_collection_view()
        self._build_search_view()

        # Right Sidebar: Now Playing + Queue
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right.set_size_request(310, -1)
        right.get_style_context().add_class("panel")
        body.pack_start(right, False, False, 0)

        np_hdr = Gtk.Label(label="Now Playing")
        np_hdr.set_xalign(0)
        np_hdr.get_style_context().add_class("section-title")
        right.pack_start(np_hdr, False, False, 0)

        self.now_art = Gtk.Image()
        self.now_art.set_size_request(256, 256)
        right.pack_start(self.now_art, False, False, 0)

        self.now_title = Gtk.Label(label=f"Ready ({DEVICE_NAME})")
        self.now_title.set_xalign(0)
        self.now_title.set_max_width_chars(24)
        self.now_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.now_title.modify_font(Pango.FontDescription("Sans Bold 13"))
        right.pack_start(self.now_title, False, False, 0)

        self.now_artist = Gtk.Label(label="Connect via Spotify or select a track")
        self.now_artist.set_xalign(0)
        self.now_artist.set_max_width_chars(28)
        self.now_artist.set_ellipsize(Pango.EllipsizeMode.END)
        self.now_artist.get_style_context().add_class("subtext")
        right.pack_start(self.now_artist, False, False, 0)

        np_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        right.pack_start(np_actions, False, False, 2)

        self.like_btn = Gtk.Button(label="♡ Like")
        self.like_btn.set_tooltip_text("Like / Unlike current song (unlike requires confirmation)")
        self.like_btn.connect("clicked", self._on_like_clicked)
        np_actions.pack_start(self.like_btn, True, True, 0)

        self.add_pl_btn = Gtk.Button(label="+ Playlist")
        self.add_pl_btn.set_tooltip_text("Add current song to a playlist")
        self.add_pl_btn.connect("clicked", self._on_add_to_playlist_clicked)
        np_actions.pack_start(self.add_pl_btn, True, True, 0)

        q_hdr = Gtk.Label(label="Up Next (Queue)")
        q_hdr.set_xalign(0)
        q_hdr.get_style_context().add_class("section-title")
        right.pack_start(q_hdr, False, False, 4)

        q_scroll = Gtk.ScrolledWindow()
        q_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        q_scroll.set_min_content_height(140)
        right.pack_start(q_scroll, True, True, 0)
        self.queue_list = Gtk.ListBox()
        self.queue_list.set_activate_on_single_click(False)
        self.queue_list.connect("row-activated", self._on_track_row_activated)
        q_scroll.add(self.queue_list)

        # --- Bottom Player Bar ---
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.get_style_context().add_class("player-bar")
        root.pack_start(bar, False, False, 0)

        # Left mini info (fixed width so long track names never shift center controls)
        mini_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mini_box.set_size_request(240, -1)
        bar.pack_start(mini_box, False, False, 0)
        self.mini_art = Gtk.Image()
        self.mini_art.set_size_request(44, 44)
        mini_box.pack_start(self.mini_art, False, False, 0)
        mini_txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        mini_txt.set_size_request(185, -1)
        mini_box.pack_start(mini_txt, False, False, 0)
        self.mini_title = Gtk.Label(label="Not playing")
        self.mini_title.set_xalign(0)
        self.mini_title.set_width_chars(22)
        self.mini_title.set_max_width_chars(22)
        self.mini_title.set_ellipsize(Pango.EllipsizeMode.END)
        mini_txt.pack_start(self.mini_title, False, False, 0)
        self.mini_artist = Gtk.Label(label="")
        self.mini_artist.set_xalign(0)
        self.mini_artist.set_width_chars(22)
        self.mini_artist.set_max_width_chars(22)
        self.mini_artist.set_ellipsize(Pango.EllipsizeMode.END)
        self.mini_artist.get_style_context().add_class("subtext")
        mini_txt.pack_start(self.mini_artist, False, False, 0)

        # Center controls + seek
        center_ctl = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        bar.pack_start(center_ctl, True, True, 0)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btns.set_halign(Gtk.Align.CENTER)
        center_ctl.pack_start(btns, False, False, 0)

        self.shuf_btn = Gtk.Button()
        self.shuf_btn.set_size_request(36, 32)
        self.shuf_btn.set_image(
            Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic", Gtk.IconSize.BUTTON)
        )
        self.shuf_btn.set_tooltip_text("Shuffle: Off")
        self.shuf_btn.connect("clicked", self._on_toggle_shuffle)
        btns.pack_start(self.shuf_btn, False, False, 0)

        prev_btn = Gtk.Button()
        prev_btn.set_size_request(36, 32)
        prev_btn.set_image(
            Gtk.Image.new_from_icon_name("media-skip-backward-symbolic", Gtk.IconSize.BUTTON)
        )
        prev_btn.connect("clicked", lambda *_: self._ctl_async(["prev"]))
        btns.pack_start(prev_btn, False, False, 0)

        self.play_btn = Gtk.Button()
        self.play_btn.set_size_request(40, 34)
        self.play_icon = Gtk.Image.new_from_icon_name(
            "media-playback-start-symbolic", Gtk.IconSize.BUTTON
        )
        self.play_btn.set_image(self.play_icon)
        self.play_btn.get_style_context().add_class("accent-btn")
        self.play_btn.connect("clicked", self._on_play_pause)
        btns.pack_start(self.play_btn, False, False, 0)

        next_btn = Gtk.Button()
        next_btn.set_size_request(36, 32)
        next_btn.set_image(
            Gtk.Image.new_from_icon_name("media-skip-forward-symbolic", Gtk.IconSize.BUTTON)
        )
        next_btn.connect("clicked", lambda *_: self._ctl_async(["next"]))
        btns.pack_start(next_btn, False, False, 0)

        self.rep_btn = Gtk.Button()
        self.rep_btn.set_size_request(54, 32)
        self.rep_icon = Gtk.Image.new_from_icon_name(
            "media-playlist-repeat-symbolic", Gtk.IconSize.BUTTON
        )
        self.rep_btn.set_image(self.rep_icon)
        self.rep_btn.set_label(" Off")
        self.rep_btn.set_always_show_image(True)
        self.rep_btn.set_tooltip_text("Repeat: Off (click for Playlist)")
        self.rep_btn.connect("clicked", self._on_cycle_repeat)
        btns.pack_start(self.rep_btn, False, False, 0)

        seek_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        center_ctl.pack_start(seek_box, False, False, 0)
        self.pos_lbl = Gtk.Label(label="0:00")
        self.pos_lbl.get_style_context().add_class("subtext")
        seek_box.pack_start(self.pos_lbl, False, False, 0)

        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1000, 100)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.connect("value-changed", self._on_seek_changed)
        seek_box.pack_start(self.seek_scale, True, True, 0)

        self.dur_lbl = Gtk.Label(label="0:00")
        self.dur_lbl.get_style_context().add_class("subtext")
        seek_box.pack_start(self.dur_lbl, False, False, 0)

        # Right: LoopyLoop + Activate + Volume
        right_ctl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.pack_end(right_ctl, False, False, 0)

        btn_a = Gtk.Button(label="A")
        btn_a.set_size_request(28, 28)
        btn_a.get_style_context().add_class("compact-btn")
        btn_a.set_tooltip_text("LoopyLoop: Set start point A at current time")
        btn_a.connect("clicked", self._on_set_loop_a)
        right_ctl.pack_start(btn_a, False, False, 0)

        btn_b = Gtk.Button(label="B")
        btn_b.set_size_request(28, 28)
        btn_b.get_style_context().add_class("compact-btn")
        btn_b.set_tooltip_text("LoopyLoop: Set end point B at current time")
        btn_b.connect("clicked", self._on_set_loop_b)
        right_ctl.pack_start(btn_b, False, False, 0)

        self.loop_btn = Gtk.Button(label="Loop")
        self.loop_btn.set_size_request(46, 28)
        self.loop_btn.get_style_context().add_class("compact-btn")
        self.loop_btn.set_tooltip_text("Toggle A-B LoopyLoop")
        self.loop_btn.connect("clicked", self._on_toggle_loop)
        right_ctl.pack_start(self.loop_btn, False, False, 0)

        btn_clr = Gtk.Button(label="×")
        btn_clr.set_size_request(26, 28)
        btn_clr.get_style_context().add_class("compact-btn")
        btn_clr.set_tooltip_text("Clear LoopyLoop A-B markers")
        btn_clr.connect("clicked", self._on_clear_loop)
        right_ctl.pack_start(btn_clr, False, False, 0)

        self.loop_lbl = Gtk.Label(label="")
        self.loop_lbl.set_size_request(64, -1)
        self.loop_lbl.get_style_context().add_class("subtext")
        right_ctl.pack_start(self.loop_lbl, False, False, 0)

        act_btn = Gtk.Button()
        act_btn.set_size_request(34, 32)
        act_btn.set_image(
            Gtk.Image.new_from_icon_name("audio-speakers-symbolic", Gtk.IconSize.BUTTON)
        )
        act_btn.set_tooltip_text("Activate this PC as Spotify Connect speaker")
        act_btn.connect("clicked", lambda *_: self._ctl_async(["activate"]))
        right_ctl.pack_start(act_btn, False, False, 0)

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 2)
        self.vol_scale.set_size_request(95, -1)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.set_value(40)
        self.vol_scale.connect("value-changed", self._on_volume_changed)
        right_ctl.pack_start(self.vol_scale, False, False, 0)

    def _make_pill(self, label: str, key: str, box: Gtk.Box, active: bool = False) -> Gtk.Button:
        btn = Gtk.Button(label=label)
        btn.get_style_context().add_class("pill-btn")
        if active:
            btn.get_style_context().add_class("pill-active")
        btn.connect("clicked", lambda *_: self._set_library_filter(key))
        box.pack_start(btn, False, False, 0)
        return btn

    def _set_library_filter(self, key: str) -> None:
        self.library_filter = key
        for k, btn in (("all", self.pill_all), ("playlists", self.pill_pl), ("made", self.pill_mfy)):
            ctx = btn.get_style_context()
            if k == key:
                ctx.add_class("pill-active")
            else:
                ctx.remove_class("pill-active")
        self._render_library()

    def _build_home_view(self) -> None:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(8)
        scroll.add(box)

        self.home_hero = AuroraHeroLabel("Welcome Back", self.theme, font_size=26)
        box.pack_start(self.home_hero, False, False, 0)

        self.home_status = Gtk.Label(label="")
        self.home_status.set_xalign(0)
        self.home_status.set_line_wrap(True)
        self.home_status.get_style_context().add_class("subtext")
        if not self.web.is_authenticated():
            self.home_status.set_text(
                "Library not connected yet — click '⚙ Setup / Login' (top right) and click OK to authorize in your browser."
            )
        box.pack_start(self.home_status, False, False, 0)

        self.home_grid = Gtk.FlowBox()
        self.home_grid.set_max_children_per_line(2)
        self.home_grid.set_min_children_per_line(2)
        self.home_grid.set_selection_mode(Gtk.SelectionMode.NONE)
        self.home_grid.set_row_spacing(12)
        self.home_grid.set_column_spacing(12)
        box.pack_start(self.home_grid, False, False, 0)

        self.mfy_hdr = Gtk.Label(label="Made For You (from your Library)")
        self.mfy_hdr.set_xalign(0)
        self.mfy_hdr.get_style_context().add_class("section-title")
        box.pack_start(self.mfy_hdr, False, False, 4)

        self.made_for_you_box = Gtk.FlowBox()
        self.made_for_you_box.set_max_children_per_line(4)
        self.made_for_you_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.made_for_you_box.set_row_spacing(8)
        self.made_for_you_box.set_column_spacing(8)
        box.pack_start(self.made_for_you_box, False, False, 0)

        rec_hdr = Gtk.Label(label="Recently Played")
        rec_hdr.set_xalign(0)
        rec_hdr.get_style_context().add_class("section-title")
        box.pack_start(rec_hdr, False, False, 4)

        self.recent_list = Gtk.ListBox()
        self.recent_list.set_activate_on_single_click(False)
        self.recent_list.connect("row-activated", self._on_track_row_activated)
        self.recent_list.connect("button-press-event", self._on_track_list_button_press)
        box.pack_start(self.recent_list, False, False, 0)

        self.center_stack.add_named(scroll, "home")

    def _build_collection_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.pack_start(hdr, False, False, 0)

        self.col_art = Gtk.Image()
        self.col_art.set_size_request(110, 110)
        hdr.pack_start(self.col_art, False, False, 0)

        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hdr.pack_start(meta, True, True, 0)
        self.col_hero = AuroraHeroLabel("Liked Songs", self.theme, font_size=28)
        meta.pack_start(self.col_hero, False, False, 0)

        self.col_sub = Gtk.Label(label="")
        self.col_sub.set_xalign(0)
        self.col_sub.get_style_context().add_class("subtext")
        meta.pack_start(self.col_sub, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta.pack_start(actions, False, False, 4)
        self.play_col_btn = Gtk.Button(label="▶ Play")
        self.play_col_btn.get_style_context().add_class("accent-btn")
        self.play_col_btn.connect("clicked", self._on_play_current_collection)
        actions.pack_start(self.play_col_btn, False, False, 0)

        shuffle_col_btn = Gtk.Button()
        shuffle_col_btn.set_image(
            Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic", Gtk.IconSize.BUTTON)
        )
        shuffle_col_btn.set_label(" Shuffle")
        shuffle_col_btn.set_always_show_image(True)
        shuffle_col_btn.set_tooltip_text("Shuffle play this collection")
        shuffle_col_btn.connect("clicked", self._on_shuffle_play_current_collection)
        actions.pack_start(shuffle_col_btn, False, False, 0)

        self.col_filter_entry = Gtk.Entry()
        self.col_filter_entry.set_placeholder_text("Filter tracks in view...")
        self.col_filter_entry.connect("changed", lambda *_: self._render_collection_tracks())
        actions.pack_start(self.col_filter_entry, True, True, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.col_vadj = scroll.get_vadjustment()
        self.col_vadj.connect("value-changed", self._on_col_scroll)
        box.pack_start(scroll, True, True, 0)
        self.col_track_list = Gtk.ListBox()
        self.col_track_list.set_activate_on_single_click(False)
        self.col_track_list.connect("row-activated", self._on_track_row_activated)
        self.col_track_list.connect("button-press-event", self._on_track_list_button_press)
        scroll.add(self.col_track_list)

        self.center_stack.add_named(box, "collection")

    def _build_search_view(self) -> None:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(8)
        scroll.add(box)

        self.search_hero = AuroraHeroLabel("Search", self.theme, font_size=24)
        box.pack_start(self.search_hero, False, False, 0)

        self.search_col_box = Gtk.FlowBox()
        self.search_col_box.set_max_children_per_line(3)
        self.search_col_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.search_col_box.set_row_spacing(6)
        self.search_col_box.set_column_spacing(6)
        box.pack_start(self.search_col_box, False, False, 0)

        self.search_track_list = Gtk.ListBox()
        self.search_track_list.set_activate_on_single_click(False)
        self.search_track_list.connect("row-activated", self._on_track_row_activated)
        self.search_track_list.connect("button-press-event", self._on_track_list_button_press)
        box.pack_start(self.search_track_list, False, False, 0)

        self.center_stack.add_named(scroll, "search")

    def _show_home(self) -> None:
        self.center_stack.set_visible_child_name("home")
        if self.web.is_authenticated():
            self._refresh_recent_async()

    def _refresh_recent_async(self) -> None:
        now = time.monotonic()
        if now - self._last_recent_refresh < 5.0:
            return
        self._last_recent_refresh = now

        def worker() -> None:
            res = self.web.get_recently_played()
            if res.is_ok():
                GLib.idle_add(self._on_recent_loaded, res.value)  # type: ignore[arg-type]

        threading.Thread(target=worker, daemon=True).start()

    def _on_recent_loaded(self, recent: tuple[Track, ...]) -> bool:
        self.recently_played = recent
        self._render_home()
        return False

    # --- Async Data & Actions ---
    def _ctl_async(self, args: list[str]) -> None:
        threading.Thread(target=lambda: self.soloist.ctl(args), daemon=True).start()

    def _check_expiry_async(self) -> None:
        days = check_soloist_expiry()
        if days is not None and days <= 10:
            msg = (
                "Soloist binary has expired — download a fresh build from developer.spotify.com/documentation/soloist"
                if days <= 0
                else f"Heads up: Soloist binary expires in {days} day(s) — update from developer.spotify.com/documentation/soloist"
            )
            GLib.idle_add(self.home_status.set_text, msg)

    def _refresh_library_async(self) -> None:
        def worker() -> None:
            try:
                pl_res = self.web.get_library_playlists()
                rec_res = self.web.get_recently_played()
                err = ""
                if not pl_res.is_ok():
                    err = pl_res.error  # type: ignore[union-attr]
                elif not rec_res.is_ok():
                    err = rec_res.error  # type: ignore[union-attr]
                GLib.idle_add(
                    self._on_library_loaded,
                    pl_res.unwrap_or(()),
                    rec_res.unwrap_or(()),
                    err,
                )
            except Exception as exc:
                GLib.idle_add(self.home_status.set_text, f"Library load error: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_library_loaded(
        self, playlists: tuple[Playlist, ...], recent: tuple[Track, ...], err: str = ""
    ) -> bool:
        self.playlists = playlists
        self.recently_played = recent
        self.home_status.set_text(f"API notice: {err}" if err else "")
        self._render_library()
        self._render_home()
        return False

    def _is_collection_active(self, pl: Playlist | None) -> bool:
        if not pl:
            return False
        ctx_uri = self.playback.context_uri
        if ctx_uri and pl.uri:
            if pl.uri == ctx_uri or pl.uri.split(":")[-1] == ctx_uri.split(":")[-1]:
                return True
        if pl.kind == "liked":
            return (
                self.playback.context_name.lower() == "liked songs"
                or self._local_liked_playing
            )
        return False

    def _update_col_play_button(self) -> None:
        if self._is_collection_active(self.current_collection):
            self.play_col_btn.set_label(
                "⏸ Playing" if self.playback.is_playing else "▶ Paused"
            )
        else:
            self.play_col_btn.set_label("▶ Play")

    def _render_library(self) -> None:
        for child in self.lib_list.get_children():
            self.lib_list.remove(child)

        q = self.lib_filter_entry.get_text().strip().lower()
        liked_items = [p for p in self.playlists if p.kind == "liked"]
        other_pls = sorted(
            (p for p in self.playlists if p.kind != "liked"),
            key=lambda p: self.recent_pl_order.get(p.uri, 0.0),
            reverse=True,
        )
        combined = self.pinned + tuple(liked_items) + tuple(other_pls)
        for pl in combined:
            if self.library_filter == "made" and pl.owner.lower() not in ("spotify", "pinned"):
                continue
            if self.library_filter == "playlists" and pl.kind == "album":
                continue
            if q and q not in pl.name.lower() and q not in pl.owner.lower():
                continue

            row = Gtk.ListBoxRow()
            row._playlist = pl  # type: ignore[attr-defined]
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hbox.set_border_width(6)
            row.add(hbox)

            img = Gtk.Image()
            img.set_size_request(48, 48)
            hbox.pack_start(img, False, False, 0)
            art_src = _collection_art(pl)
            if art_src:
                self._load_image_into(art_src, img, 48)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            hbox.pack_start(vbox, True, True, 0)
            lbl = Gtk.Label(label=pl.name)
            lbl.set_xalign(0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            is_active_pl = self._is_collection_active(pl)
            if is_active_pl:
                lbl.get_style_context().add_class("playing-title")
            vbox.pack_start(lbl, False, False, 0)
            sub = Gtk.Label(label=f"{pl.kind.title()} • {pl.owner}")
            sub.set_xalign(0)
            sub.set_ellipsize(Pango.EllipsizeMode.END)
            sub.get_style_context().add_class("subtext")
            vbox.pack_start(sub, False, False, 0)

            if is_active_pl:
                spk = Gtk.Image.new_from_icon_name(
                    "audio-volume-high-symbolic"
                    if self.playback.is_playing
                    else "media-playback-pause-symbolic",
                    Gtk.IconSize.MENU,
                )
                spk.get_style_context().add_class("playing-title")
                hbox.pack_end(spk, False, False, 0)

            self.lib_list.add(row)
        self.lib_list.show_all()

    def _render_home(self) -> None:
        for box in (self.home_grid, self.made_for_you_box):
            for ch in box.get_children():
                box.remove(ch)
        for ch in self.recent_list.get_children():
            self.recent_list.remove(ch)

        for pl in self.playlists[:8]:
            btn = Gtk.Button()
            btn.set_size_request(-1, 76)
            btn.get_style_context().add_class("card-btn")
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            btn.add(hbox)
            img = Gtk.Image()
            img.set_size_request(64, 64)
            hbox.pack_start(img, False, False, 0)
            art_src = _collection_art(pl)
            if art_src:
                self._load_image_into(art_src, img, 64)
            lbl = Gtk.Label(label=pl.name)
            lbl.set_xalign(0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.get_style_context().add_class("home-card-title")
            hbox.pack_start(lbl, True, True, 0)
            btn.connect("clicked", lambda _b, p=pl: self._open_collection(p))
            self.home_grid.add(btn)

        made = [p for p in self.playlists if p.owner.lower() == "spotify"][:8]
        self.mfy_hdr.set_visible(bool(made))
        self.made_for_you_box.set_visible(bool(made))
        for pl in made:
            btn = Gtk.Button()
            btn.get_style_context().add_class("card-btn")
            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            btn.add(vbox)
            img = Gtk.Image()
            img.set_size_request(88, 88)
            vbox.pack_start(img, False, False, 0)
            if pl.image_url:
                self._load_image_into(pl.image_url, img, 88)
            lbl = Gtk.Label(label=pl.name)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            vbox.pack_start(lbl, False, False, 0)
            btn.connect("clicked", lambda _b, p=pl: self._open_collection(p))
            self.made_for_you_box.add(btn)

        for idx, t in enumerate(self.recently_played, 1):
            self.recent_list.add(self._make_track_row(idx, t))

        self.home_grid.show_all()
        self.made_for_you_box.show_all()
        self.recent_list.show_all()

    def _on_library_activated(self, _box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        pl: Playlist | None = getattr(row, "_playlist", None)
        if pl:
            self._open_collection(pl)

    def _on_pin_dialog(self, *_) -> None:
        dialog = Gtk.Dialog(title="Pin Spotify Link / URI", transient_for=self, flags=0)
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OK, Gtk.ResponseType.OK,
        )
        area = dialog.get_content_area()
        area.set_border_width(12)
        area.set_spacing(8)

        area.add(Gtk.Label(label="Name (e.g. Discover Weekly):"))
        name_entry = Gtk.Entry()
        name_entry.set_placeholder_text("Discover Weekly")
        area.add(name_entry)

        area.add(Gtk.Label(label="Spotify Link or URI:"))
        uri_entry = Gtk.Entry()
        uri_entry.set_placeholder_text("https://open.spotify.com/playlist/...")
        area.add(uri_entry)

        dialog.show_all()
        resp = dialog.run()
        name = name_entry.get_text().strip() or "Pinned"
        uri = normalize_spotify_uri(uri_entry.get_text())
        dialog.destroy()

        if resp == Gtk.ResponseType.OK and uri:
            self.pinned = (*self.pinned, Playlist(uri=uri, name=name, owner="Pinned", kind="pinned"))
            save_pinned(self.pinned)
            self._render_library()

    def _on_library_button_press(
        self, listbox: Gtk.ListBox, event: Gdk.EventButton
    ) -> bool:
        if event.button != 3:
            return False
        row = listbox.get_row_at_y(int(event.y))
        if not row:
            return False
        pl: Playlist | None = getattr(row, "_playlist", None)
        if not pl or pl.kind != "pinned":
            return False
        listbox.select_row(row)
        menu = Gtk.Menu()
        img_item = Gtk.MenuItem(label="Set Cover Image...")
        img_item.connect("activate", lambda *_: self._set_pinned_image(pl.uri))
        menu.append(img_item)
        if pl.image_url:
            clr_item = Gtk.MenuItem(label="Clear Cover Image")
            clr_item.connect("activate", lambda *_: self._clear_pinned_image(pl.uri))
            menu.append(clr_item)
        item = Gtk.MenuItem(label=f'Unpin "{pl.name}"')
        item.connect("activate", lambda *_: self._unpin(pl.uri))
        menu.append(item)
        menu.show_all()
        self._active_menu = menu
        menu.popup_at_pointer(event)
        return True

    def _set_pinned_image(self, uri: str) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Choose Cover Image",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        flt = Gtk.FileFilter()
        flt.set_name("Images (PNG, JPG, WebP, SVG)")
        for pat in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.svg"):
            flt.add_pattern(pat)
        dlg.add_filter(flt)
        resp = dlg.run()
        path = dlg.get_filename() or ""
        dlg.destroy()
        if resp != Gtk.ResponseType.OK or not path:
            return
        self.pinned = tuple(
            Playlist(
                uri=p.uri,
                name=p.name,
                owner=p.owner,
                kind=p.kind,
                image_url=path if p.uri == uri else p.image_url,
                total_tracks=p.total_tracks,
            )
            for p in self.pinned
        )
        save_pinned(self.pinned)
        self._render_library()
        if self.current_collection and self.current_collection.uri == uri:
            self._load_image_into(path, self.col_art, 110)

    def _clear_pinned_image(self, uri: str) -> None:
        self.pinned = tuple(
            Playlist(
                uri=p.uri,
                name=p.name,
                owner=p.owner,
                kind=p.kind,
                image_url="" if p.uri == uri else p.image_url,
                total_tracks=p.total_tracks,
            )
            for p in self.pinned
        )
        save_pinned(self.pinned)
        self._render_library()

    def _unpin(self, uri: str) -> None:
        self.pinned = tuple(p for p in self.pinned if p.uri != uri)
        save_pinned(self.pinned)
        self._render_library()

    def _refresh_liked_status(self, uri: str) -> None:
        if not uri or not self.web.is_authenticated():
            return
        self._checked_liked_uri = uri

        def worker() -> None:
            res = self.web.is_track_liked(uri)
            if res.is_ok():
                GLib.idle_add(self._set_liked_ui, bool(res.value))  # type: ignore[union-attr]

        threading.Thread(target=worker, daemon=True).start()

    def _set_liked_ui(self, liked: bool) -> bool:
        self._current_track_liked = liked
        ctx = self.like_btn.get_style_context()
        if liked:
            ctx.add_class("pill-active")
            self.like_btn.set_label("♥ Liked")
        else:
            ctx.remove_class("pill-active")
            self.like_btn.set_label("♡ Like")
        return False

    def _on_like_clicked(self, *_) -> None:
        track = self.playback.track
        if not track or not track.uri or not self.web.is_authenticated():
            return
        if self._current_track_liked:
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.NONE,
                text=f'Remove "{track.name}" from Liked Songs?',
            )
            dlg.format_secondary_text("Confirm removal so you don't lose liked songs by accident.")
            dlg.add_button("Keep Liked", Gtk.ResponseType.CANCEL)
            dlg.add_button("Remove", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.CANCEL)
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
                return

            def unlike_worker() -> None:
                res = self.web.unlike_track(track.uri)
                if res.is_ok():
                    GLib.idle_add(self._set_liked_ui, False)
                else:
                    GLib.idle_add(self._show_action_error, str(res.error))  # type: ignore[union-attr]

            threading.Thread(target=unlike_worker, daemon=True).start()
        else:
            def like_worker() -> None:
                res = self.web.like_track(track.uri)
                if res.is_ok():
                    GLib.idle_add(self._set_liked_ui, True)
                else:
                    GLib.idle_add(self._show_action_error, str(res.error))  # type: ignore[union-attr]

            threading.Thread(target=like_worker, daemon=True).start()

    def _on_add_to_playlist_clicked(self, *_) -> None:
        track = self.playback.track
        if not track or not track.uri or not self.web.is_authenticated():
            return
        editable = [p for p in self.playlists if p.kind == "playlist"]
        if not editable:
            return

        dlg = Gtk.Dialog(title=f'Add "{track.name}" to Playlist', transient_for=self, flags=0)
        dlg.set_default_size(340, 380)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        area = dlg.get_content_area()
        area.set_border_width(8)
        area.set_spacing(6)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        area.pack_start(scroll, True, True, 0)
        lb = Gtk.ListBox()
        scroll.add(lb)

        chosen: list[Playlist] = []
        for pl in editable:
            row = Gtk.ListBoxRow()
            row._pl = pl  # type: ignore[attr-defined]
            lbl = Gtk.Label(label=f"{pl.name} ({pl.owner})")
            lbl.set_xalign(0)
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(6)
            lbl.set_margin_start(6)
            row.add(lbl)
            lb.add(row)

        def on_pick(_box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
            pl = getattr(row, "_pl", None)
            if pl:
                chosen.append(pl)
                dlg.response(Gtk.ResponseType.OK)

        lb.connect("row-activated", on_pick)
        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.OK and chosen:
            target = chosen[0]

            def add_worker() -> None:
                res = self.web.add_to_playlist(target.uri, track.uri)
                if not res.is_ok():
                    GLib.idle_add(self._show_action_error, str(res.error))  # type: ignore[union-attr]

            threading.Thread(target=add_worker, daemon=True).start()

    def _show_action_error(self, msg: str) -> bool:
        self.home_status.set_text(f"Action failed (re-authorize in Setup if needed): {msg}")
        return False

    def _on_toggle_aurora(self, *_) -> None:
        self.backdrop.enabled = not self.backdrop.enabled
        ctx = self.aurora_btn.get_style_context()
        if self.backdrop.enabled:
            ctx.add_class("pill-active")
        else:
            ctx.remove_class("pill-active")
        self._prefs["aurora_enabled"] = self.backdrop.enabled
        save_prefs(self._prefs)
        self.backdrop.queue_draw()

    def _on_switch_headless(self, *_) -> None:
        self._detach_headless = True
        self._on_close()

    def _mark_collection_played(self, pl: Playlist | None) -> None:
        if not pl or pl.kind == "liked" or not pl.uri:
            return
        self.recent_pl_order[pl.uri] = time.time()
        save_recent_playlist_order(self.recent_pl_order)
        self._render_library()

    def _open_collection(self, pl: Playlist) -> None:
        self._col_render_limit = 200
        self.current_collection = pl
        self._update_col_play_button()
        self.col_hero.set_text(pl.name)
        self.col_sub.set_text(f"{pl.kind.title()} • {pl.owner}")
        self.col_filter_entry.set_text("")
        art_src = _collection_art(pl)
        if art_src:
            self._load_image_into(art_src, self.col_art, 110)
        else:
            self.col_art.clear()
        self.center_stack.set_visible_child_name("collection")

        if pl.kind == "pinned":
            cached = load_pinned_tracks(pl.uri)
            self.col_sub.set_text(
                f"Pinned • {len(cached)} tracks cached ({current_iso_week()})"
                if cached
                else "Pinned • Click ▶ Play to load & cache this week's tracks"
            )
            self.current_collection_tracks = cached
            self._render_collection_tracks()
            if cached and self.web.is_authenticated() and any(
                not (t.uri and t.duration_ms and t.image_url) for t in cached
            ):
                self._enrich_pinned_tracks_async(pl.uri, cached)
            return

        if pl.kind == "liked":
            cached_liked, _ = load_liked_cache()
            if cached_liked:
                self.col_sub.set_text(f"Liked • You • {len(cached_liked)} songs (cached)")
                self.current_collection_tracks = cached_liked
                self._render_collection_tracks()

        def worker() -> None:
            if pl.kind == "liked":
                cached_tracks, cached_total = load_liked_cache()
                cached_uris = {t.uri for t in cached_tracks}
                all_liked: list[Track] = []
                next_url: str | None = None
                total = cached_total
                while len(all_liked) < 2000:
                    if self.current_collection is not pl:
                        return
                    res = self.web.get_liked_songs_page(next_url=next_url, limit=50)
                    if not res.is_ok():
                        break
                    page_tracks, next_url, total = res.value  # type: ignore[misc]
                    if not page_tracks:
                        break
                    # Fast incremental sync when cache exists and total hasn't shrunk
                    if (
                        not all_liked
                        and cached_tracks
                        and total >= cached_total
                        and any(t.uri in cached_uris for t in page_tracks)
                    ):
                        new_head = [t for t in page_tracks if t.uri not in cached_uris]
                        merged = tuple(new_head) + cached_tracks
                        if len(merged) == total or len(new_head) < len(page_tracks):
                            save_liked_cache(merged, total)
                            GLib.idle_add(self._on_collection_tracks_for, pl, merged)
                            return
                    all_liked.extend(page_tracks)
                    if not next_url or len(all_liked) % 250 == 0 or len(all_liked) <= 50:
                        GLib.idle_add(self._on_collection_tracks_for, pl, tuple(all_liked))
                    if not next_url:
                        break
                if all_liked:
                    final = tuple(all_liked)
                    save_liked_cache(final, total or len(final))
                    GLib.idle_add(self._on_collection_tracks_for, pl, final)
                return
            elif pl.kind == "album":
                res = self.web.get_album_tracks(pl.uri)
            else:
                res = self.web.get_playlist_tracks(pl.uri, limit=100)
            GLib.idle_add(self._on_collection_tracks_for, pl, res.unwrap_or(()))

        threading.Thread(target=worker, daemon=True).start()

    def _on_collection_tracks_for(self, pl: Playlist, tracks: tuple[Track, ...]) -> bool:
        if self.current_collection is not pl:
            return False
        self.current_collection_tracks = tracks
        if pl.kind == "liked":
            self.col_sub.set_text(f"Liked • You • {len(tracks)} songs")
        self._render_collection_tracks()
        return False

    def _on_col_scroll(self, adj: Gtk.Adjustment) -> None:
        self.backdrop.pause_briefly(0.25)
        if adj.get_upper() <= adj.get_page_size():
            return
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - 320:
            self._maybe_append_more_tracks()

    def _filtered_collection_matches(self) -> list[tuple[int, Track]]:
        q = self.col_filter_entry.get_text().strip().lower()
        return [
            (idx, t)
            for idx, t in enumerate(self.current_collection_tracks, 1)
            if not q or q in t.name.lower() or q in t.artists.lower()
        ]

    def _maybe_append_more_tracks(self) -> None:
        matches = self._filtered_collection_matches()
        if self._col_render_limit >= len(matches):
            return
        old_limit = self._col_render_limit
        self._col_render_limit += 200
        children = self.col_track_list.get_children()
        if children and getattr(children[-1], "_is_more_row", False):
            self.col_track_list.remove(children[-1])
        for idx, t in matches[old_limit : self._col_render_limit]:
            self.col_track_list.add(self._make_track_row(idx, t))
        if len(matches) > self._col_render_limit:
            more_row = Gtk.ListBoxRow()
            more_row._is_more_row = True  # type: ignore[attr-defined]
            more_btn = Gtk.Button(
                label=f"Show 200 more ({len(matches) - self._col_render_limit} remaining)"
            )
            more_btn.connect("clicked", self._on_show_more_tracks)
            more_row.add(more_btn)
            self.col_track_list.add(more_row)
        self.col_track_list.show_all()

    def _render_collection_tracks(self) -> None:
        for ch in self.col_track_list.get_children():
            self.col_track_list.remove(ch)
        matches = self._filtered_collection_matches()
        for idx, t in matches[: self._col_render_limit]:
            self.col_track_list.add(self._make_track_row(idx, t))
        if len(matches) > self._col_render_limit:
            more_row = Gtk.ListBoxRow()
            more_row._is_more_row = True  # type: ignore[attr-defined]
            more_btn = Gtk.Button(
                label=f"Show 200 more ({len(matches) - self._col_render_limit} remaining)"
            )
            more_btn.connect("clicked", self._on_show_more_tracks)
            more_row.add(more_btn)
            self.col_track_list.add(more_row)
        self.col_track_list.show_all()

    def _on_show_more_tracks(self, *_) -> None:
        self._maybe_append_more_tracks()

    def _make_track_row(self, idx: int, t: Track) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row._track = t  # type: ignore[attr-defined]
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hbox.set_border_width(8)
        row.add(hbox)

        num = Gtk.Label(label=str(idx))
        num.set_size_request(28, -1)
        num.get_style_context().add_class("subtext")
        hbox.pack_start(num, False, False, 0)

        art_img = Gtk.Image()
        art_img.set_size_request(46, 46)
        hbox.pack_start(art_img, False, False, 0)
        if t.image_url:
            self._load_image_into(t.image_url, art_img, 46)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        hbox.pack_start(title_box, True, True, 0)
        title = Gtk.Label(label=t.name)
        title.set_xalign(0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title_box.pack_start(title, False, False, 0)
        art = Gtk.Label(label=t.artists)
        art.set_xalign(0)
        art.set_ellipsize(Pango.EllipsizeMode.END)
        art.get_style_context().add_class("subtext")
        title_box.pack_start(art, False, False, 0)

        alb = Gtk.Label(label=t.album)
        alb.set_xalign(0)
        alb.set_size_request(140, -1)
        alb.set_ellipsize(Pango.EllipsizeMode.END)
        alb.get_style_context().add_class("subtext")
        hbox.pack_start(alb, False, False, 0)

        dur = Gtk.Label(label=format_ms(t.duration_ms))
        dur.set_size_request(46, -1)
        dur.get_style_context().add_class("subtext")
        hbox.pack_end(dur, False, False, 0)
        return row

    def _on_track_list_button_press(
        self, listbox: Gtk.ListBox, event: Gdk.EventButton
    ) -> bool:
        if event.button != 3:
            return False
        row = listbox.get_row_at_y(int(event.y))
        if not row:
            return False
        t: Track | None = getattr(row, "_track", None)
        if not t:
            return False
        listbox.select_row(row)
        menu = Gtk.Menu()
        q_item = Gtk.MenuItem(label="Add to Queue")
        q_item.connect("activate", lambda *_: self._add_track_to_queue(t))
        menu.append(q_item)
        menu.show_all()
        self._active_menu = menu
        menu.popup_at_pointer(event)
        return True

    def _add_track_to_queue(self, t: Track) -> None:
        def worker() -> None:
            uri = t.uri
            if not uri and t.name and self.web.is_authenticated():
                res = self.web.search(f"{t.name} {t.artists}".strip())
                tracks, _ = res.unwrap_or(((), ()))
                if tracks:
                    uri = tracks[0].uri
            if uri:
                self.soloist.ctl(["add-to-queue", uri])
                q_res = self.soloist.fetch_queue(10)
                if q_res.is_ok():
                    GLib.idle_add(self._apply_queue_ui, q_res.value)  # type: ignore[arg-type]

        threading.Thread(target=worker, daemon=True).start()

    def _on_track_row_activated(self, box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        t: Track | None = getattr(row, "_track", None)
        if not t:
            return
        if box is self.col_track_list:
            self._mark_collection_played(self.current_collection)
            if self.current_collection and self.current_collection.kind == "pinned":
                pl_uri = self.current_collection.uri
                tracks_snapshot = self.current_collection_tracks

                def play_pinned_track() -> None:
                    target_uri = t.uri
                    if not target_uri and t.name and self.web.is_authenticated():
                        s_res = self.web.search(f"{t.name} {t.artists}".strip())
                        s_tracks, _ = s_res.unwrap_or(((), ()))
                        if s_tracks and s_tracks[0].uri:
                            target_uri = s_tracks[0].uri
                            updated = tuple(
                                Track(
                                    uri=target_uri if ct == t else ct.uri,
                                    name=ct.name,
                                    artists=ct.artists,
                                    album=ct.album,
                                    duration_ms=ct.duration_ms,
                                    image_url=ct.image_url,
                                )
                                for ct in tracks_snapshot
                            )
                            save_pinned_tracks(pl_uri, updated)
                            GLib.idle_add(self._on_pinned_captured, pl_uri, updated)
                    if not target_uri:
                        return
                    self.soloist.ctl(["activate"])
                    if self.web.is_authenticated():
                        res = self.web.play_context(context_uri=pl_uri, offset_uri=target_uri)
                        if res.is_ok():
                            return
                    self.soloist.ctl(["play", target_uri])

                threading.Thread(target=play_pinned_track, daemon=True).start()
                return
        if t.uri:
            if (
                box is self.col_track_list
                and self.current_collection
                and self.web.is_authenticated()
            ):
                col = self.current_collection
                tracks_snapshot = self.current_collection_tracks

                def play_with_context() -> None:
                    self.soloist.ctl(["activate"])
                    if col.kind in ("playlist", "album") and col.uri:
                        self._local_liked_playing = False
                        res = self.web.play_context(context_uri=col.uri, offset_uri=t.uri)
                    elif col.kind == "liked":
                        self._local_liked_playing = True
                        if self.playback.shuffle:
                            pool = [ct.uri for ct in tracks_snapshot if ct.uri and ct.uri != t.uri]
                            random.shuffle(pool)
                            uris = [t.uri, *pool[:79]]
                        else:
                            try:
                                idx = tracks_snapshot.index(t)
                            except ValueError:
                                idx = 0
                            uris = [ct.uri for ct in tracks_snapshot[idx : idx + 80] if ct.uri]
                        res = self.web.play_context(uris=uris)
                    else:
                        res = self.web.play_context(uris=[t.uri])
                    if not res.is_ok():
                        self.soloist.ctl(["play", t.uri])

                threading.Thread(target=play_with_context, daemon=True).start()
                return
            self._ctl_async(["play", t.uri])
            return
        if t.name and self.web.is_authenticated():
            def resolve_and_play() -> None:
                res = self.web.search(f"{t.name} {t.artists}".strip())
                tracks, _ = res.unwrap_or(((), ()))
                if tracks and tracks[0].uri:
                    self.soloist.ctl(["play", tracks[0].uri])

            threading.Thread(target=resolve_and_play, daemon=True).start()

    def _on_shuffle_play_current_collection(self, *_) -> None:
        if not self.current_collection:
            return
        self._mark_collection_played(self.current_collection)
        col = self.current_collection
        tracks_snapshot = self.current_collection_tracks

        def worker() -> None:
            self.soloist.ctl(["activate"])
            self.soloist.ctl(["shuffle", "on"])
            if col.kind == "liked":
                self._local_liked_playing = True
                pool = [ct.uri for ct in tracks_snapshot if ct.uri]
                random.shuffle(pool)
                uris = pool[:80]
                if uris and self.web.is_authenticated():
                    res = self.web.play_context(uris=uris)
                    if not res.is_ok():
                        self.soloist.ctl(["play", uris[0]])
                elif uris:
                    self.soloist.ctl(["play", uris[0]])
                GLib.idle_add(self._update_col_play_button)
                GLib.idle_add(self._render_library)
                return
            self._local_liked_playing = False
            if col.kind in ("playlist", "album") and self.web.is_authenticated():
                res = self.web.play_context(context_uri=col.uri)
                if not res.is_ok():
                    self.soloist.ctl(["play", col.uri])
            else:
                self.soloist.ctl(["play", col.uri])

        threading.Thread(target=worker, daemon=True).start()

    def _on_play_current_collection(self, *_) -> None:
        if self._is_collection_active(self.current_collection):
            self._on_play_pause()
            return
        self._mark_collection_played(self.current_collection)
        if self.current_collection and self.current_collection.kind == "pinned":
            uri = self.current_collection.uri
            was_shuffled = self.playback.shuffle

            def play_and_capture() -> None:
                if was_shuffled:
                    self.soloist.ctl(["shuffle", "off"])
                self.soloist.ctl(["play", uri])
                time.sleep(2.0)
                now_res = self.soloist.fetch_now()
                q_res = self.soloist.fetch_queue(35)
                if was_shuffled:
                    self.soloist.ctl(["shuffle", "on"])
                captured: list[Track] = []
                if now_res.is_ok() and now_res.value.track:  # type: ignore[union-attr]
                    captured.append(now_res.value.track)  # type: ignore[union-attr]
                if q_res.is_ok():
                    captured.extend(q_res.value)  # type: ignore[union-attr]
                if captured:
                    t_tuple = tuple(captured)
                    save_pinned_tracks(uri, t_tuple)
                    GLib.idle_add(self._on_pinned_captured, uri, t_tuple)

            threading.Thread(target=play_and_capture, daemon=True).start()
            return
        if self.current_collection and self.current_collection.uri != "spotify:collection:tracks":
            self._local_liked_playing = False
            col = self.current_collection
            if col.kind in ("playlist", "album") and self.web.is_authenticated():
                def play_col() -> None:
                    self.soloist.ctl(["activate"])
                    res = self.web.play_context(context_uri=col.uri)
                    if not res.is_ok():
                        self.soloist.ctl(["play", col.uri])

                threading.Thread(target=play_col, daemon=True).start()
            else:
                self._ctl_async(["play", col.uri])
        elif self.current_collection_tracks:
            self._local_liked_playing = True
            tracks_snapshot = self.current_collection_tracks
            if self.web.is_authenticated():
                def play_liked() -> None:
                    self.soloist.ctl(["activate"])
                    if self.playback.shuffle:
                        pool = [ct.uri for ct in tracks_snapshot if ct.uri]
                        random.shuffle(pool)
                        uris = pool[:80]
                    else:
                        uris = [ct.uri for ct in tracks_snapshot[:80] if ct.uri]
                    res = self.web.play_context(uris=uris)
                    if not res.is_ok() and uris:
                        self.soloist.ctl(["play", uris[0]])

                threading.Thread(target=play_liked, daemon=True).start()
            else:
                self._ctl_async(["play", tracks_snapshot[0].uri])
            self._update_col_play_button()
            self._render_library()

    def _enrich_pinned_tracks_async(self, pl_uri: str, tracks: tuple[Track, ...]) -> None:
        def worker() -> None:
            enriched: list[Track] = []
            changed = False
            for t in tracks:
                if t.uri and t.duration_ms > 0 and t.image_url:
                    enriched.append(t)
                    continue
                res = self.web.search(f"{t.name} {t.artists}".strip())
                s_tracks, _ = res.unwrap_or(((), ()))
                if s_tracks:
                    m = s_tracks[0]
                    enriched.append(
                        Track(
                            uri=m.uri or t.uri,
                            name=t.name or m.name,
                            artists=t.artists or m.artists,
                            album=m.album or t.album,
                            duration_ms=m.duration_ms or t.duration_ms,
                            image_url=m.image_url or t.image_url,
                        )
                    )
                    changed = True
                else:
                    enriched.append(t)
                time.sleep(0.05)
            if changed:
                final = tuple(enriched)
                save_pinned_tracks(pl_uri, final)
                GLib.idle_add(self._on_pinned_captured, pl_uri, final)

        threading.Thread(target=worker, daemon=True).start()

    def _on_pinned_captured(self, uri: str, tracks: tuple[Track, ...]) -> bool:
        if self.current_collection and self.current_collection.uri == uri:
            self.col_sub.set_text(
                f"Pinned • {len(tracks)} tracks cached ({current_iso_week()})"
            )
            self.current_collection_tracks = tracks
            self._render_collection_tracks()
        return False

    def _on_search(self, *_) -> None:
        raw = self.search_entry.get_text().strip()
        if not raw:
            return
        uri = normalize_spotify_uri(raw)
        if uri.startswith("spotify:"):
            self._ctl_async(["play", uri])
            return
        if not self.web.is_authenticated():
            self._open_setup_dialog(initial=False)
            return

        self.search_hero.set_text(f"Search: {raw}")
        self.center_stack.set_visible_child_name("search")

        def worker() -> None:
            res = self.web.search(raw)
            tracks, cols = res.unwrap_or(((), ()))
            GLib.idle_add(self._on_search_results, tracks, cols)

        threading.Thread(target=worker, daemon=True).start()

    def _on_search_and_play(self, *_) -> None:
        raw = self.search_entry.get_text().strip()
        if not raw:
            return
        uri = normalize_spotify_uri(raw)
        if uri.startswith("spotify:"):
            self._ctl_async(["play", uri])
            return
        if not self.web.is_authenticated():
            self._open_setup_dialog(initial=False)
            return

        def worker() -> None:
            res = self.web.search(raw)
            tracks, cols = res.unwrap_or(((), ()))
            if tracks and tracks[0].uri:
                self.soloist.ctl(["play", tracks[0].uri])
            GLib.idle_add(self._on_search_results, tracks, cols)

        self.search_hero.set_text(f"Search: {raw}")
        self.center_stack.set_visible_child_name("search")
        threading.Thread(target=worker, daemon=True).start()

    def _on_open_web(self, *_) -> None:
        raw = self.search_entry.get_text().strip()
        if raw.startswith("https://open.spotify.com/"):
            webbrowser.open(raw)
            return
        t = self.playback.track
        if t and t.uri.startswith("spotify:track:"):
            tid = t.uri.split(":")[-1]
            webbrowser.open(f"https://open.spotify.com/track/{tid}")
            return
        webbrowser.open("https://open.spotify.com")

    def _on_search_results(
        self, tracks: tuple[Track, ...], cols: tuple[Playlist, ...]
    ) -> bool:
        for ch in self.search_col_box.get_children():
            self.search_col_box.remove(ch)
        for ch in self.search_track_list.get_children():
            self.search_track_list.remove(ch)

        for pl in cols[:6]:
            btn = Gtk.Button()
            btn.get_style_context().add_class("card-btn")
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            btn.add(hbox)
            img = Gtk.Image()
            img.set_size_request(48, 48)
            hbox.pack_start(img, False, False, 0)
            art_src = _collection_art(pl)
            if art_src:
                self._load_image_into(art_src, img, 48)
            lbl = Gtk.Label(label=f"{pl.name} ({pl.kind})")
            lbl.set_xalign(0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            hbox.pack_start(lbl, True, True, 0)
            btn.connect("clicked", lambda _b, p=pl: self._open_collection(p))
            self.search_col_box.add(btn)
        for idx, t in enumerate(tracks, 1):
            self.search_track_list.add(self._make_track_row(idx, t))

        self.search_col_box.show_all()
        self.search_track_list.show_all()
        return False

    # --- Playback, Seek, Volume, LoopyLoop ---
    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if isinstance(self.get_focus(), Gtk.Entry):
            return False
        key = event.keyval
        if key in (Gdk.KEY_space, Gdk.KEY_AudioPlay, Gdk.KEY_AudioPause):
            self._on_play_pause()
            return True
        if key == Gdk.KEY_AudioNext:
            self._ctl_async(["next"])
            return True
        if key == Gdk.KEY_AudioPrev:
            self._ctl_async(["prev"])
            return True
        return False

    def _on_play_pause(self, *_) -> None:
        self._ctl_async(["pause" if self.playback.is_playing else "play"])

    def _on_toggle_shuffle(self, *_) -> None:
        target = not self.playback.shuffle
        self.playback = replace(self.playback, shuffle=target)
        self._apply_playback_ui(self.playback)

        def worker() -> None:
            self.soloist.ctl(["shuffle", "on" if target else "off"])
            time.sleep(0.35)
            now_res = self.soloist.fetch_now()
            if now_res.is_ok():
                GLib.idle_add(self._apply_playback_ui, now_res.value)  # type: ignore[arg-type]
            self._refresh_queue_once()

        threading.Thread(target=worker, daemon=True).start()

    def _on_cycle_repeat(self, *_) -> None:
        order = {"off": "context", "context": "track", "track": "off"}
        nxt = order.get(self.playback.repeat, "off")
        self.playback = replace(self.playback, repeat=nxt)
        self._apply_playback_ui(self.playback)

        def worker() -> None:
            self.soloist.ctl(["repeat", nxt])
            time.sleep(0.35)
            now_res = self.soloist.fetch_now()
            if now_res.is_ok():
                GLib.idle_add(self._apply_playback_ui, now_res.value)  # type: ignore[arg-type]
            self._refresh_queue_once()

        threading.Thread(target=worker, daemon=True).start()

    def _on_seek_changed(self, scale: Gtk.Scale) -> None:
        if self._ignore_seek:
            return
        self._ctl_async(["seek", str(int(scale.get_value()))])

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
        if self._ignore_vol:
            return
        if self._vol_timer is not None:
            GLib.source_remove(self._vol_timer)
        val = int(round(scale.get_value()))
        self._vol_timer = GLib.timeout_add(120, self._send_volume, val)

    def _send_volume(self, val: int) -> bool:
        self._vol_timer = None
        self._ctl_async(["volume", str(val)])
        return False

    def _on_set_loop_a(self, *_) -> None:
        self.loop = LoopRange(
            a_ms=self.playback.position_ms,
            b_ms=self.loop.b_ms,
            enabled=self.loop.enabled,
        )
        self._refresh_loop_ui()

    def _on_set_loop_b(self, *_) -> None:
        b = self.playback.position_ms
        a = self.loop.a_ms if self.loop.a_ms is not None else 0
        self.loop = LoopRange(a_ms=a, b_ms=b, enabled=True if b > a + 250 else self.loop.enabled)
        self._refresh_loop_ui()

    def _on_toggle_loop(self, *_) -> None:
        self.loop = LoopRange(a_ms=self.loop.a_ms, b_ms=self.loop.b_ms, enabled=not self.loop.enabled)
        self._refresh_loop_ui()

    def _on_clear_loop(self, *_) -> None:
        self.loop = LoopRange()
        self._refresh_loop_ui()

    def _refresh_loop_ui(self) -> None:
        ctx = self.loop_btn.get_style_context()
        if self.loop.enabled:
            ctx.add_class("loop-active")
        else:
            ctx.remove_class("loop-active")
        a_txt = format_ms(self.loop.a_ms) if self.loop.a_ms is not None else "--"
        b_txt = format_ms(self.loop.b_ms) if self.loop.b_ms is not None else "--"
        self.loop_lbl.set_text("" if (a_txt == "--" and b_txt == "--") else f"{a_txt}→{b_txt}")

    # --- WebSocket Stream + Local Position Interpolation ---
    def _ws_loop(self) -> None:
        def on_playback(pb: PlaybackState, anchor_ms: int, ts_ms: int, speed: float) -> None:
            self._pos_anchor_ms = anchor_ms
            self._pos_ts_ms = ts_ms
            self._pos_speed = speed
            GLib.idle_add(self._apply_playback_ui, pb)

        def on_unpaired() -> None:
            GLib.idle_add(self._show_unpaired_hint)

        stream_ws_events(
            self.soloist.data_dir,
            self._stop_event,
            on_playback,
            on_unpaired,
        )

    def _on_progress_tick(self) -> bool:
        if not self.running:
            return False
        err = self.soloist.poll_exit_error()
        if err:
            self._show_soloist_error(err)
            return False
        if self._suppress_ui_updates or not self.playback.track:
            return True
        if self.playback.is_playing and self._pos_ts_ms > 0 and self._pos_speed > 0:
            elapsed = max(0, int(time.time() * 1000) - self._pos_ts_ms)
            pos = self._pos_anchor_ms + int(elapsed * self._pos_speed)
            dur = self.playback.track.duration_ms
            if dur > 0:
                pos = min(pos, dur)
            self.playback = replace(self.playback, position_ms=pos)
            target = should_loop_seek(self.playback, self.loop)
            if target is not None and (time.monotonic() - self._last_loop_seek_ts) > 0.6:
                self._last_loop_seek_ts = time.monotonic()
                self._ctl_async(["seek", str(target)])
            self.pos_lbl.set_text(format_ms(pos))
            if dur > 0:
                self._ignore_seek = True
                self.seek_scale.set_value(min(dur, pos))
                self._ignore_seek = False
        return True

    def _show_unpaired_hint(self) -> bool:
        self.now_title.set_text("Pair Soloist once")
        self.now_artist.set_text(
            f"Open Spotify on your phone (same Wi-Fi) → Connect → '{DEVICE_NAME}'"
        )
        return False

    def _show_soloist_error(self, err: str) -> bool:
        self.now_title.set_text("Soloist stopped")
        self.now_artist.set_text(err.splitlines()[-1])
        return False

    def _apply_playback_ui(self, pb: PlaybackState) -> bool:
        if self._suppress_ui_updates:
            return False
        self.playback = pb
        self.mpris.update(pb)
        self.play_icon.set_from_icon_name(
            "media-playback-pause-symbolic" if pb.is_playing else "media-playback-start-symbolic",
            Gtk.IconSize.BUTTON,
        )

        shuf_ctx = self.shuf_btn.get_style_context()
        if pb.shuffle:
            shuf_ctx.add_class("pill-active")
            self.shuf_btn.set_tooltip_text("Shuffle: On (click to turn off)")
        else:
            shuf_ctx.remove_class("pill-active")
            self.shuf_btn.set_tooltip_text("Shuffle: Off (click to turn on)")

        rep_ctx = self.rep_btn.get_style_context()
        rep_ctx.remove_class("pill-active")
        rep_ctx.remove_class("loop-active")
        if pb.repeat == "track":
            rep_ctx.add_class("loop-active")
            self.rep_icon.set_from_icon_name(
                "media-playlist-repeat-song-symbolic", Gtk.IconSize.BUTTON
            )
            self.rep_btn.set_label(" 1")
            self.rep_btn.set_tooltip_text("Repeat: This Song (click for Off)")
        elif pb.repeat == "context":
            rep_ctx.add_class("pill-active")
            self.rep_icon.set_from_icon_name(
                "media-playlist-repeat-symbolic", Gtk.IconSize.BUTTON
            )
            self.rep_btn.set_label(" All")
            self.rep_btn.set_tooltip_text("Repeat: Playlist (click for This Song)")
        else:
            self.rep_icon.set_from_icon_name(
                "media-playlist-repeat-symbolic", Gtk.IconSize.BUTTON
            )
            self.rep_btn.set_label(" Off")
            self.rep_btn.set_tooltip_text("Repeat: Off (click for Playlist)")
        if pb.track:
            self.now_title.set_text(pb.track.name)
            self.now_artist.set_text(pb.track.artists)
            self.mini_title.set_text(pb.track.name)
            self.mini_artist.set_text(pb.track.artists)
            dur = pb.track.duration_ms
            self.pos_lbl.set_text(format_ms(pb.position_ms))
            self.dur_lbl.set_text(format_ms(dur))
            if dur > 0:
                self._ignore_seek = True
                self.seek_scale.set_range(0, dur)
                self.seek_scale.set_value(min(dur, pb.position_ms))
                self._ignore_seek = False
            if pb.track.uri and pb.track.uri != self._checked_liked_uri:
                self._refresh_liked_status(pb.track.uri)
                if self.web.is_authenticated():
                    self._refresh_recent_async()
            if pb.track.uri and pb.track.uri != self._last_queue_track_uri:
                self._last_queue_track_uri = pb.track.uri
                threading.Thread(target=self._refresh_queue_once, daemon=True).start()
            if pb.track.image_url and pb.track.image_url != self._current_art_url:
                self._current_art_url = pb.track.image_url
                self._load_image_into(pb.track.image_url, self.now_art, 256)
                self._load_image_into(pb.track.image_url, self.mini_art, 44)
        self._ignore_vol = True
        self.vol_scale.set_value(pb.volume)
        self._ignore_vol = False

        if pb.context_uri:
            ctx_id = pb.context_uri.split(":")[-1]
            if any(
                p.kind != "liked" and p.uri.split(":")[-1] == ctx_id
                for p in (self.playlists + self.pinned)
            ):
                self._local_liked_playing = False
        self._update_col_play_button()
        ctx_key = (pb.context_uri, pb.context_name, pb.is_playing, self._local_liked_playing)
        if ctx_key != self._last_playing_ctx:
            self._last_playing_ctx = ctx_key
            self._render_library()
        return False

    def _refresh_queue_once(self) -> None:
        q_res = self.soloist.fetch_queue(10)
        if q_res.is_ok():
            GLib.idle_add(self._apply_queue_ui, q_res.value)  # type: ignore[arg-type]
        # Soloist often pre-buffers only ~3 tracks immediately on context switch;
        # re-check shortly after so the full queue appears.
        time.sleep(1.5)
        if not self.running:
            return
        q_res2 = self.soloist.fetch_queue(10)
        if q_res2.is_ok():
            GLib.idle_add(self._apply_queue_ui, q_res2.value)  # type: ignore[arg-type]

    def _apply_queue_ui(self, tracks: tuple[Track, ...]) -> bool:
        key = tuple((t.name, t.artists) for t in tracks)
        if key == self._last_queue_key:
            return False
        self._last_queue_key = key

        for ch in self.queue_list.get_children():
            self.queue_list.remove(ch)
        for t in tracks:
            row = Gtk.ListBoxRow()
            row._track = t  # type: ignore[attr-defined]
            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            vbox.set_border_width(4)
            row.add(vbox)

            title = Gtk.Label(label=t.name)
            title.set_xalign(0)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            vbox.pack_start(title, False, False, 0)

            if t.artists:
                art = Gtk.Label(label=t.artists)
                art.set_xalign(0)
                art.set_ellipsize(Pango.EllipsizeMode.END)
                art.get_style_context().add_class("subtext")
                vbox.pack_start(art, False, False, 0)

            self.queue_list.add(row)
        self.queue_list.show_all()
        return False

    def _load_image_into(self, url: str, widget: Gtk.Image, size: int) -> None:
        cache_key = (url, size)
        cached_pb = self._pixbuf_cache.get(cache_key)
        if cached_pb is not None:
            widget.set_from_pixbuf(cached_pb)
            return
        if os.path.isfile(url):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(url, size, size, True)
                if pb:
                    if len(self._pixbuf_cache) > 250:
                        self._pixbuf_cache.clear()
                    self._pixbuf_cache[cache_key] = pb
                    widget.set_from_pixbuf(pb)
            except Exception:
                pass
            return

        def worker() -> None:
            res = fetch_cached_image(url)
            if not res.is_ok():
                return
            pb = _pixbuf_from_bytes(res.value, size)  # type: ignore[arg-type]
            if pb:
                def apply_pb() -> bool:
                    if len(self._pixbuf_cache) > 250:
                        self._pixbuf_cache.clear()
                    self._pixbuf_cache[cache_key] = pb
                    widget.set_from_pixbuf(pb)
                    return False

                GLib.idle_add(apply_pb)

        threading.Thread(target=worker, daemon=True).start()

    # --- Setup Dialog (Soloist API Key + Spotify Web API Client ID) ---
    def _open_setup_dialog(self, initial: bool) -> None:
        dialog = Gtk.Dialog(title="Light Spotify Setup", transient_for=self, flags=0)
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OK, Gtk.ResponseType.OK,
        )
        area = dialog.get_content_area()
        area.set_border_width(12)
        area.set_spacing(8)

        area.add(Gtk.Label(label="1. Spotify Soloist API Key (leave blank if already saved):"))
        key_entry = Gtk.Entry()
        key_entry.set_visibility(False)
        key_entry.set_placeholder_text("Paste Soloist API key...")
        area.add(key_entry)

        area.add(Gtk.Label(label="2. Spotify Developer Client ID (for Library, Search & Art):"))
        cid_entry = Gtk.Entry()
        cid_entry.set_text(str(load_auth_config().get("client_id") or ""))
        cid_entry.set_placeholder_text("Optional: paste Client ID (redirect http://127.0.0.1:8989/login)")
        area.add(cid_entry)

        dialog.show_all()
        resp = dialog.run()
        soloist_key = key_entry.get_text().strip()
        client_id = cid_entry.get_text().strip()
        dialog.destroy()

        if resp != Gtk.ResponseType.OK:
            return

        if soloist_key:
            save_soloist_api_key(soloist_key)
        if client_id:
            self._run_web_oauth(client_id)
        if initial and soloist_key:
            self.soloist.stop()
            self.soloist.start()

    def _run_web_oauth(self, client_id: str) -> None:
        res = start_pkce_login(client_id)
        if not res.is_ok():
            self.home_status.set_text(f"OAuth start failed: {res.error}")  # type: ignore[union-attr]
            return
        url, done, box = res.value  # type: ignore[misc]
        self.home_status.set_text("Waiting for browser authorization...")
        webbrowser.open(url)

        def wait_login() -> None:
            done.wait(timeout=180)
            fin = finish_pkce_login(box)
            if fin.is_ok():
                self.web.reload()
                self._refresh_library_async()
            else:
                GLib.idle_add(
                    self.home_status.set_text,
                    f"Spotify login failed: {fin.error}",  # type: ignore[union-attr]
                )

        threading.Thread(target=wait_login, daemon=True).start()

    def _on_close(self, *_) -> bool:
        self.running = False
        self._stop_event.set()
        self.backdrop.stop()
        self.home_hero.stop()
        self.col_hero.stop()
        self.search_hero.stop()
        self.mpris.stop()
        if not self._detach_headless:
            self.soloist.stop()
        Gtk.main_quit()
        return False
