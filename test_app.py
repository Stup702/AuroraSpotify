"""Comprehensive regression test suite for Aurora Spotify."""

import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, "/home/stup/projects/AuroraSpotify")

from gi.repository import GLib  # noqa: E402

from models import (  # noqa: E402
    Err,
    LoopRange,
    Ok,
    PlaybackState,
    Theme,
    Track,
    format_ms,
    normalize_hex,
    normalize_spotify_uri,
    parse_color_ini,
    should_loop_seek,
)
from mpris import MprisService, _loop_to_mpris, _mpris_to_loop  # noqa: E402
from soloist_client import (  # noqa: E402
    SoloistProcess,
    decode_now_json,
    has_soloist_api_key,
    parse_soloist_build_date,
    soloist_days_remaining,
)
from spotify_api import SpotifyWebClient, _parse_track_items  # noqa: E402
import ui  # noqa: E402


class TestModels(unittest.TestCase):
    def test_result_ok_and_err(self) -> None:
        ok = Ok(10).map(lambda x: x * 2)
        self.assertTrue(ok.is_ok())
        self.assertEqual(ok.unwrap_or(0), 20)

        err = Err("boom").map(lambda x: x * 2)
        self.assertFalse(err.is_ok())
        self.assertEqual(err.unwrap_or(99), 99)

    def test_normalize_hex(self) -> None:
        self.assertEqual(normalize_hex("4DFFC3", "#000000"), "#4dffc3")
        self.assertEqual(normalize_hex("#8a7dff", "#000000"), "#8a7dff")
        self.assertEqual(normalize_hex("invalid", "#123456"), "#123456")

    def test_parse_color_ini_and_comments(self) -> None:
        ini = """
        [Base]
        main = 02040a ; midnight
        button = #4dffc3 # mint
        bad-hex = zzzzzz
        """
        theme = parse_color_ini(ini)
        self.assertEqual(theme.main, "#02040a")
        self.assertEqual(theme.button, "#4dffc3")
        self.assertEqual(theme.text, Theme().text)

    def test_parse_aurora_ini_file(self) -> None:
        path = os.path.expanduser("~/.config/light_spotify_app/color.ini")
        if not os.path.isfile(path):
            self.skipTest("User color.ini not present")
        with open(path, "r", encoding="utf-8") as f:
            theme = parse_color_ini(f.read())
        self.assertEqual(theme.main, "#02040a")
        self.assertEqual(theme.button, "#4dffc3")
        self.assertEqual(theme.button_active, "#8a7dff")

    def test_normalize_spotify_uri_variants(self) -> None:
        self.assertEqual(
            normalize_spotify_uri("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC?si=123"),
            "spotify:track:4uLU6hMCjMI75M1A2tKUQC",
        )
        self.assertEqual(
            normalize_spotify_uri("https://open.spotify.com/intl-en/playlist/37i9dQZEVXcXlI58JdWz2C"),
            "spotify:playlist:37i9dQZEVXcXlI58JdWz2C",
        )
        self.assertEqual(normalize_spotify_uri("spotify:album:xyz"), "spotify:album:xyz")

    def test_format_ms_edge_cases(self) -> None:
        self.assertEqual(format_ms(-500), "0:00")
        self.assertEqual(format_ms(0), "0:00")
        self.assertEqual(format_ms(65000), "1:05")
        self.assertEqual(format_ms(3661000), "61:01")

    def test_should_loop_seek_guards(self) -> None:
        pb_play = PlaybackState(is_playing=True, position_ms=12500)
        pb_early = PlaybackState(is_playing=True, position_ms=9000)
        pb_pause = PlaybackState(is_playing=False, position_ms=12500)

        self.assertEqual(should_loop_seek(pb_play, LoopRange(5000, 12000, True)), 5000)
        self.assertIsNone(should_loop_seek(pb_early, LoopRange(5000, 12000, True)))
        self.assertIsNone(should_loop_seek(pb_pause, LoopRange(5000, 12000, True)))
        self.assertIsNone(should_loop_seek(pb_play, LoopRange(5000, 12000, False)))
        self.assertIsNone(should_loop_seek(pb_play, LoopRange(5000, 5100, True)))
        self.assertIsNone(should_loop_seek(pb_play, LoopRange(None, 12000, True)))


class TestSoloistClient(unittest.TestCase):
    def test_decode_now_json_soloist_v2_and_context(self) -> None:
        payload = json.dumps(
            {
                "status": "playing",
                "volume": 150,  # clamped to 100
                "options": {"shuffle": True, "repeat": "context"},
                "position": {"position_ms": 65863},
                "context": {
                    "uri": "spotify:playlist:abc",
                    "decorations": {"identity": {"name": "Adore"}},
                },
                "item": {
                    "uri": "spotify:track:123",
                    "decorations": {
                        "identity": {"name": "Test Song"},
                        "visual_identity": {"cover": [{"url": "https://img/large", "size": "large"}]},
                        "parent": {"entity": {"decorations": {"identity": {"name": "Test Album"}}}},
                        "creators": [{"entity": {"decorations": {"identity": {"name": "Lorde"}}}}],
                        "playback": {"duration_ms": 155587},
                    },
                },
            }
        )
        res = decode_now_json(payload)
        self.assertTrue(res.is_ok())
        pb = res.value  # type: ignore[union-attr]
        self.assertTrue(pb.is_playing)
        self.assertEqual(pb.volume, 100)
        self.assertTrue(pb.shuffle)
        self.assertEqual(pb.repeat, "context")
        self.assertEqual(pb.context_uri, "spotify:playlist:abc")
        self.assertEqual(pb.context_name, "Adore")
        self.assertEqual(pb.track.name, "Test Song")  # type: ignore[union-attr]
        self.assertEqual(pb.track.artists, "Lorde")  # type: ignore[union-attr]

    def test_decode_now_json_interpolates_and_clamps_position(self) -> None:
        now_ms = int(datetime.datetime.now().timestamp() * 1000) - 5000
        payload = json.dumps(
            {
                "status": "playing",
                "position": {"position_ms": 10000, "timestamp_ms": now_ms, "speed": 1.0},
                "item": {
                    "uri": "spotify:track:1",
                    "decorations": {"identity": {"name": "S"}, "playback": {"duration_ms": 12000}},
                },
            }
        )
        res = decode_now_json(payload)
        self.assertTrue(res.is_ok())
        # 10000 + 5000 = 15000, clamped to duration 12000
        self.assertEqual(res.value.position_ms, 12000)  # type: ignore[union-attr]

    def test_decode_invalid_and_non_dict_json(self) -> None:
        self.assertFalse(decode_now_json("{bad").is_ok())
        self.assertFalse(decode_now_json("[]").is_ok())

    def test_soloist_expiry_parser(self) -> None:
        bdate = parse_soloist_build_date(
            "soloist 2.0.0.26 build 1797228068 (20261214) (g9ed23c064a) (linux/x86_64)"
        )
        self.assertEqual(bdate, datetime.date(2026, 12, 14))
        self.assertEqual(soloist_days_remaining(bdate, datetime.date(2026, 12, 14)), 90)  # type: ignore[arg-type]
        self.assertEqual(soloist_days_remaining(bdate, datetime.date(2027, 3, 14)), 0)  # type: ignore[arg-type]
        self.assertIsNone(parse_soloist_build_date("no date here"))

    def test_has_soloist_api_key_credentials_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(has_soloist_api_key(tmp))
            cred_dir = os.path.join(tmp, "credentials")
            os.makedirs(cred_dir)
            key_file = os.path.join(cred_dir, "api_key")
            with open(key_file, "w", encoding="utf-8") as f:
                f.write("")
            self.assertFalse(has_soloist_api_key(tmp))
            with open(key_file, "w", encoding="utf-8") as f:
                f.write("spak_test_123")
            self.assertTrue(has_soloist_api_key(tmp))

    def test_fetch_queue_strips_tags(self) -> None:
        proc = SoloistProcess()
        sample = (
            "Queue:\n"
            "  1. [autoplay] Golden Brown - The Stranglers\n"
            "  2. [queue] Glass Walls - Nik Ammar\n"
            "  3. [context] Shelter - WYS (spotify:track:999)\n"
        )
        with patch.object(proc, "ctl", return_value=Ok(sample)):
            res = proc.fetch_queue(10)
        self.assertTrue(res.is_ok())
        tracks = res.value  # type: ignore[union-attr]
        self.assertEqual(len(tracks), 3)
        self.assertEqual(tracks[0].name, "Golden Brown")
        self.assertEqual(tracks[0].artists, "The Stranglers")
        self.assertEqual(tracks[1].name, "Glass Walls")
        self.assertEqual(tracks[2].uri, "spotify:track:999")


class TestSpotifyApi(unittest.TestCase):
    def test_parse_track_items_2026_item_key_and_legacy_track_key(self) -> None:
        items = [
            {"item": {"uri": "spotify:track:1", "name": "New Schema", "artists": [{"name": "A"}]}},
            {"track": {"uri": "spotify:track:2", "name": "Old Schema", "artists": [{"name": "B"}]}},
            {"item": None},
        ]
        parsed = _parse_track_items(items)
        self.assertEqual([t.name for t in parsed], ["New Schema", "Old Schema"])

    def test_recently_played_deduplicates_preserving_order(self) -> None:
        client = SpotifyWebClient()
        payload = {
            "items": [
                {"track": {"uri": "spotify:track:1", "name": "A", "artists": []}},
                {"track": {"uri": "spotify:track:1", "name": "A", "artists": []}},
                {"track": {"uri": "spotify:track:2", "name": "B", "artists": []}},
                {"track": {"uri": "spotify:track:1", "name": "A", "artists": []}},
            ]
        }
        with patch.object(client, "_get_json", return_value=Ok(payload)):
            res = client.get_recently_played(10)
        self.assertTrue(res.is_ok())
        self.assertEqual([t.uri for t in res.value], ["spotify:track:1", "spotify:track:2"])  # type: ignore[union-attr]

    def test_search_uses_limit_10(self) -> None:
        client = SpotifyWebClient()
        with patch.object(client, "_get_json", return_value=Ok({"tracks": {"items": []}})) as m:
            client.search("adele")
        called_url = m.call_args[0][0]
        self.assertIn("limit=10", called_url)

    def test_play_context_requires_target(self) -> None:
        client = SpotifyWebClient()
        self.assertFalse(client.play_context().is_ok())
        with patch.object(client, "_request_json", return_value=Ok(None)) as m:
            res = client.play_context(context_uri="spotify:playlist:1", offset_uri="spotify:track:2")
        self.assertTrue(res.is_ok())
        self.assertEqual(
            m.call_args[0][2],
            {"context_uri": "spotify:playlist:1", "offset": {"uri": "spotify:track:2"}},
        )


class TestMprisAndUiHelpers(unittest.TestCase):
    def test_mpris_loop_mapping(self) -> None:
        for repeat, mpris_s in (("off", "None"), ("context", "Playlist"), ("track", "Track")):
            self.assertEqual(_loop_to_mpris(repeat), mpris_s)
            self.assertEqual(_mpris_to_loop(mpris_s), repeat)

    def test_mpris_properties_changed_variant_encoding(self) -> None:
        svc = MprisService(lambda _: None, lambda: None, lambda: None)
        svc._pb = PlaybackState(
            is_playing=True,
            track=Track(uri="spotify:track:1", name="With you", artists="Cécile Corbel", duration_ms=180000),
        )
        variant = GLib.Variant(
            "(sa{sv}as)",
            (
                "org.mpris.MediaPlayer2.Player",
                {"PlaybackStatus": GLib.Variant("s", "Playing"), "Metadata": svc._metadata_variant()},
                [],
            ),
        )
        self.assertEqual(variant.get_type_string(), "(sa{sv}as)")

    def test_build_css_disables_theme_gradients(self) -> None:
        css = ui.build_css(Theme())
        self.assertIn("background-image: none;", css)
        self.assertIn("box-shadow: none;", css)
        self.assertIn("button.accent-btn", css)

    def test_pinned_tracks_weekly_cache_and_rollover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "pinned_tracks.json")
            with patch.object(ui, "CONFIG_DIR", tmp), patch.object(ui, "PINNED_TRACKS_FILE", cache_file):
                tracks = (Track(uri="", name="Song 1", artists="Artist 1"),)
                ui.save_pinned_tracks("spotify:playlist:dw", tracks)
                loaded = ui.load_pinned_tracks("spotify:playlist:dw")
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].name, "Song 1")

                # Simulate Monday week rollover
                with patch.object(ui, "current_iso_week", return_value="1999-W01"):
                    self.assertEqual(ui.load_pinned_tracks("spotify:playlist:dw"), ())


if __name__ == "__main__":
    unittest.main()
