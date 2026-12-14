"""MPRIS2 D-Bus service (org.mpris.MediaPlayer2.spotify) for hardware keys & Dhruva Dock."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from models import PlaybackState  # noqa: E402

BUS_NAME = "org.mpris.MediaPlayer2.spotify"
OBJ_PATH = "/org/mpris/MediaPlayer2"

MPRIS_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek">
      <arg direction="in" name="Offset" type="x"/>
    </method>
    <method name="SetPosition">
      <arg direction="in" name="TrackId" type="o"/>
      <arg direction="in" name="Position" type="x"/>
    </method>
    <signal name="Seeked">
      <arg name="Position" type="x"/>
    </signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="readwrite"/>
    <property name="Rate" type="d" access="readwrite"/>
    <property name="Shuffle" type="b" access="readwrite"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""


def _loop_to_mpris(repeat: str) -> str:
    return {"track": "Track", "context": "Playlist"}.get(repeat, "None")


def _mpris_to_loop(status: str) -> str:
    return {"Track": "track", "Playlist": "context"}.get(status, "off")


class MprisService:
    """Exposes Soloist playback over org.mpris.MediaPlayer2.spotify on Session D-Bus."""

    def __init__(
        self,
        on_ctl: Callable[[list[str]], None],
        on_raise: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_ctl = on_ctl
        self._on_raise = on_raise
        self._on_quit = on_quit
        self._pb = PlaybackState()
        self._conn: Gio.DBusConnection | None = None
        self._reg_ids: list[int] = []
        self._owner_id = 0
        self._node_info = Gio.DBusNodeInfo.new_for_xml(MPRIS_XML)
        self._last_sig: tuple[Any, ...] = ()

    def start(self) -> None:
        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            None,
            None,
        )

    def stop(self) -> None:
        if self._conn:
            for rid in self._reg_ids:
                self._conn.unregister_object(rid)
            self._reg_ids.clear()
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0

    def update(self, pb: PlaybackState) -> None:
        self._pb = pb
        if not self._conn:
            return
        t = pb.track
        sig = (
            pb.is_playing,
            pb.shuffle,
            pb.repeat,
            pb.volume,
            t.uri if t else "",
            t.name if t else "",
            t.artists if t else "",
            t.image_url if t else "",
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig
        changed = GLib.Variant(
            "a{sv}",
            {
                "PlaybackStatus": GLib.Variant("s", self._playback_status()),
                "LoopStatus": GLib.Variant("s", _loop_to_mpris(pb.repeat)),
                "Shuffle": GLib.Variant("b", pb.shuffle),
                "Volume": GLib.Variant("d", pb.volume / 100.0),
                "Metadata": self._metadata_variant(),
            },
        )
        self._conn.emit_signal(
            None,
            OBJ_PATH,
            "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            GLib.Variant(
                "(sa{sv}as)",
                ("org.mpris.MediaPlayer2.Player", changed.unpack(), []),
            ),
        )

    def _playback_status(self) -> str:
        if not self._pb.track:
            return "Stopped"
        return "Playing" if self._pb.is_playing else "Paused"

    def _metadata_variant(self) -> GLib.Variant:
        t = self._pb.track
        if not t:
            return GLib.Variant("a{sv}", {})
        tid = "/org/mpris/MediaPlayer2/Track/" + (t.uri.split(":")[-1] or "current")
        meta: dict[str, GLib.Variant] = {
            "mpris:trackid": GLib.Variant("o", tid),
            "mpris:length": GLib.Variant("x", max(0, t.duration_ms) * 1000),
            "xesam:title": GLib.Variant("s", t.name),
            "xesam:artist": GLib.Variant("as", [a.strip() for a in t.artists.split(",") if a.strip()] or ["Unknown"]),
            "xesam:album": GLib.Variant("s", t.album),
        }
        if t.image_url:
            meta["mpris:artUrl"] = GLib.Variant("s", t.image_url)
        return GLib.Variant("a{sv}", meta)

    def _on_bus_acquired(self, conn: Gio.DBusConnection, _name: str) -> None:
        self._conn = conn
        for iface in self._node_info.interfaces:
            rid = conn.register_object(
                OBJ_PATH,
                iface,
                self._handle_method_call,
                self._handle_get_property,
                self._handle_set_property,
            )
            if rid:
                self._reg_ids.append(rid)

    def _handle_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface_name: str,
        method_name: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if iface_name == "org.mpris.MediaPlayer2":
            if method_name == "Raise":
                GLib.idle_add(self._on_raise)
            elif method_name == "Quit":
                GLib.idle_add(self._on_quit)
        elif iface_name == "org.mpris.MediaPlayer2.Player":
            if method_name == "PlayPause":
                self._on_ctl(["pause" if self._pb.is_playing else "play"])
            elif method_name == "Play":
                self._on_ctl(["play"])
            elif method_name in ("Pause", "Stop"):
                self._on_ctl(["pause"])
            elif method_name == "Next":
                self._on_ctl(["next"])
            elif method_name == "Previous":
                self._on_ctl(["prev"])
            elif method_name == "Seek":
                offset_us = int(params.unpack()[0])
                target_ms = max(0, self._pb.position_ms + offset_us // 1000)
                self._on_ctl(["seek", str(target_ms)])
            elif method_name == "SetPosition":
                pos_us = int(params.unpack()[1])
                self._on_ctl(["seek", str(max(0, pos_us // 1000))])
        invocation.return_value(None)

    def _handle_get_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface_name: str,
        prop_name: str,
    ) -> GLib.Variant | None:
        if iface_name == "org.mpris.MediaPlayer2":
            props = {
                "CanQuit": GLib.Variant("b", True),
                "CanRaise": GLib.Variant("b", True),
                "HasTrackList": GLib.Variant("b", False),
                "Identity": GLib.Variant("s", "Aurora Spotify"),
                "DesktopEntry": GLib.Variant("s", "light-spotify"),
            }
            return props.get(prop_name)
        if iface_name == "org.mpris.MediaPlayer2.Player":
            props = {
                "PlaybackStatus": GLib.Variant("s", self._playback_status()),
                "LoopStatus": GLib.Variant("s", _loop_to_mpris(self._pb.repeat)),
                "Rate": GLib.Variant("d", 1.0),
                "Shuffle": GLib.Variant("b", self._pb.shuffle),
                "Metadata": self._metadata_variant(),
                "Volume": GLib.Variant("d", self._pb.volume / 100.0),
                "Position": GLib.Variant("x", max(0, self._pb.position_ms) * 1000),
                "MinimumRate": GLib.Variant("d", 1.0),
                "MaximumRate": GLib.Variant("d", 1.0),
                "CanGoNext": GLib.Variant("b", True),
                "CanGoPrevious": GLib.Variant("b", True),
                "CanPlay": GLib.Variant("b", True),
                "CanPause": GLib.Variant("b", True),
                "CanSeek": GLib.Variant("b", True),
                "CanControl": GLib.Variant("b", True),
            }
            return props.get(prop_name)
        return None

    def _handle_set_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface_name: str,
        prop_name: str,
        value: GLib.Variant,
    ) -> bool:
        if iface_name != "org.mpris.MediaPlayer2.Player":
            return False
        if prop_name == "Volume":
            vol = max(0, min(100, int(round(float(value.unpack()) * 100))))
            self._on_ctl(["volume", str(vol)])
            return True
        if prop_name == "Shuffle":
            self._on_ctl(["shuffle", "on" if bool(value.unpack()) else "off"])
            return True
        if prop_name == "LoopStatus":
            self._on_ctl(["repeat", _mpris_to_loop(str(value.unpack()))])
            return True
        return False
