"""Unit tests for pure functional models and decoders."""

import datetime
import sys
import unittest

sys.path.insert(0, "/home/stup/.local/share/light_spotify_app")

from models import (  # noqa: E402
    LoopRange,
    PlaybackState,
    format_ms,
    normalize_spotify_uri,
    parse_color_ini,
    should_loop_seek,
)
from soloist_client import (  # noqa: E402
    decode_now_json,
    parse_soloist_build_date,
    soloist_days_remaining,
)


class TestModels(unittest.TestCase):
    def test_parse_aurora_ini(self) -> None:
        with open("/home/stup/.config/light_spotify_app/color.ini", "r", encoding="utf-8") as f:
            theme = parse_color_ini(f.read())
        self.assertEqual(theme.main, "#02040a")
        self.assertEqual(theme.button, "#4dffc3")
        self.assertEqual(theme.button_active, "#8a7dff")

    def test_normalize_spotify_uri(self) -> None:
        self.assertEqual(
            normalize_spotify_uri("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC?si=123"),
            "spotify:track:4uLU6hMCjMI75M1A2tKUQC",
        )
        self.assertEqual(normalize_spotify_uri("spotify:playlist:abc"), "spotify:playlist:abc")

    def test_format_ms(self) -> None:
        self.assertEqual(format_ms(0), "0:00")
        self.assertEqual(format_ms(65000), "1:05")

    def test_should_loop_seek(self) -> None:
        pb = PlaybackState(is_playing=True, position_ms=12500)
        self.assertEqual(should_loop_seek(pb, LoopRange(a_ms=5000, b_ms=12000, enabled=True)), 5000)
        self.assertIsNone(should_loop_seek(pb, LoopRange(a_ms=5000, b_ms=12000, enabled=False)))
        self.assertIsNone(should_loop_seek(PlaybackState(is_playing=False, position_ms=12500), LoopRange(a_ms=5000, b_ms=12000, enabled=True)))

    def test_decode_now_json(self) -> None:
        res = decode_now_json('{"is_playing": true, "position_ms": 22000, "volume": 65, "track": {"name": "Epic", "uri": "spotify:track:1", "duration_ms": 262000, "artists": [{"name": "Scottish Fish"}]}}')
        self.assertTrue(res.is_ok())
        pb = res.value  # type: ignore[union-attr]
        self.assertTrue(pb.is_playing)
        self.assertEqual(pb.volume, 65)
        self.assertEqual(pb.track.name, "Epic")  # type: ignore[union-attr]
        self.assertEqual(pb.track.artists, "Scottish Fish")  # type: ignore[union-attr]

    def test_decode_now_json_soloist_v2(self) -> None:
        payload = (
            '{"status":"playing","volume":71,"options":{"shuffle":true,"repeat":"context"},'
            '"position":{"position_ms":65863},'
            '"context":{"uri":"spotify:playlist:abc","decorations":{"identity":{"name":"Adore"}}},'
            '"item":{"uri":"spotify:track:123","decorations":{"identity":{"name":"Test Song"},'
            '"visual_identity":{"cover":[{"url":"https://img/large","size":"large"}]},'
            '"parent":{"entity":{"decorations":{"identity":{"name":"Test Album"}}}},'
            '"creators":[{"entity":{"decorations":{"identity":{"name":"Lorde"}}}}],'
            '"playback":{"duration_ms":155587}}}}'
        )
        res = decode_now_json(payload)
        self.assertTrue(res.is_ok())
        pb = res.value  # type: ignore[union-attr]
        self.assertTrue(pb.is_playing)
        self.assertEqual(pb.position_ms, 65863)
        self.assertEqual(pb.volume, 71)
        self.assertTrue(pb.shuffle)
        self.assertEqual(pb.repeat, "context")
        self.assertEqual(pb.context_uri, "spotify:playlist:abc")
        self.assertEqual(pb.context_name, "Adore")
        self.assertEqual(pb.track.name, "Test Song")  # type: ignore[union-attr]
        self.assertEqual(pb.track.artists, "Lorde")  # type: ignore[union-attr]
        self.assertEqual(pb.track.image_url, "https://img/large")  # type: ignore[union-attr]
        self.assertEqual(pb.track.duration_ms, 155587)  # type: ignore[union-attr]

    def test_decode_invalid_json(self) -> None:
        res = decode_now_json("{bad")
        self.assertFalse(res.is_ok())

    def test_soloist_expiry_parser(self) -> None:
        bdate = parse_soloist_build_date(
            "soloist 2.0.0.26 build 1797228068 (20261214) (g9ed23c064a) (linux/x86_64)"
        )
        self.assertEqual(bdate, datetime.date(2026, 12, 14))
        self.assertEqual(soloist_days_remaining(bdate, datetime.date(2026, 12, 14)), 90)  # type: ignore[arg-type]
        self.assertEqual(soloist_days_remaining(bdate, datetime.date(2027, 3, 10)), 4)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
