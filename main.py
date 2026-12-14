#!/usr/bin/env python3
"""Entry point for Light Spotify (Soloist + Aurora GTK3)."""

from __future__ import annotations

import ctypes
import os
import signal
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from models import Theme, parse_color_ini  # noqa: E402
from ui import LightSpotifyApp  # noqa: E402

COLOR_INI_PATH = os.path.expanduser("~/.config/light_spotify_app/color.ini")
ICON_PATH = os.path.expanduser("~/.local/share/icons/hicolor/scalable/apps/light-spotify.svg")


def load_theme() -> Theme:
    if not os.path.isfile(COLOR_INI_PATH):
        return Theme()
    try:
        with open(COLOR_INI_PATH, "r", encoding="utf-8") as f:
            return parse_color_ini(f.read())
    except OSError:
        return Theme()


def _set_process_name(name: str) -> None:
    """Set Linux /proc/self/comm (max 15 bytes) so process monitors show our app name."""
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(15, name.encode("utf-8")[:15], 0, 0, 0)
    except OSError:
        pass


def main() -> None:
    _set_process_name("aurora-spotify")
    if "--stop" in sys.argv:
        from soloist_client import stop_running_soloist

        stopped = stop_running_soloist()
        print("Stopped soloist." if stopped else "Soloist is not running.")
        return

    if "--headless" in sys.argv:
        from soloist_client import DEVICE_NAME, SOLOIST_BIN, SOLOIST_DATA_DIR

        os.execv(
            SOLOIST_BIN,
            [
                SOLOIST_BIN,
                "-n",
                DEVICE_NAME,
                "-D",
                SOLOIST_DATA_DIR,
                "-w",
                "127.0.0.1:0",
                "-z",
                "200",
            ],
        )
        return

    GLib.set_prgname("light_spotify_app")
    if os.path.isfile(ICON_PATH):
        Gtk.Window.set_default_icon_from_file(ICON_PATH)
    app = LightSpotifyApp(load_theme())
    signal.signal(signal.SIGINT, lambda *_: app._on_close())
    signal.signal(signal.SIGTERM, lambda *_: app._on_close())
    app.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
