"""Tests for built-in PoE2 streamer profiles, URL validation, and target persistence."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_poe2_market_watch.models import WatchTarget, parse_target_line
from astrbot_plugin_poe2_market_watch.streamer_profiles import (
    lookup_streamer_profile,
    normalize_twitch_url,
)


class StreamerProfileTests(unittest.TestCase):
    def test_lookup_matches_by_account_and_alias(self):
        twitch, specialty = lookup_streamer_profile("Belton#3929")
        self.assertEqual(twitch, "https://www.twitch.tv/beltonpoe")
        self.assertIn("镜子装", specialty)

        twitch2, specialty2 = lookup_streamer_profile("unknown#0000", "老匹")
        self.assertEqual(twitch2, "https://www.twitch.tv/poogf01")
        self.assertIn("镜子", specialty2)

        twitch3, specialty3 = lookup_streamer_profile("Kisun33#7777")
        self.assertEqual(twitch3, "https://www.twitch.tv/kisun33")
        self.assertIn("法杖", specialty3)

    def test_normalize_twitch_url_handles_handles_and_blocks_xss(self):
        self.assertEqual(
            normalize_twitch_url("beltonpoe"),
            "https://www.twitch.tv/beltonpoe",
        )
        self.assertEqual(
            normalize_twitch_url("twitch.tv/fubgun"),
            "https://twitch.tv/fubgun",
        )
        self.assertEqual(normalize_twitch_url("javascript:alert(1)"), "")
        self.assertEqual(normalize_twitch_url("data:text/html,hi"), "")

    def test_watch_target_persists_twitch_and_specialty(self):
        parsed = parse_target_line(
            "TestAcc#1234 | 测试大佬 | 做装大佬 | 2d | twitch=testuser | 特点=专攻法杖"
        )
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.twitch_url, "https://www.twitch.tv/testuser")
        self.assertEqual(parsed.specialty, "专攻法杖")

        restored = WatchTarget.from_dict(parsed.to_dict())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.twitch_url, "https://www.twitch.tv/testuser")
        self.assertEqual(restored.specialty, "专攻法杖")


if __name__ == "__main__":
    unittest.main()
