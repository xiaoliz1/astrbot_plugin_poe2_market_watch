"""Unit tests for v1.11.0 features: cold/hot tiered polling, sniper keywords, mirror shop profiles."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_poe2_market_watch.formatter import format_listing_notification
from astrbot_plugin_poe2_market_watch.models import (
    COLD_STREAK_THRESHOLD,
    WatchTarget,
    match_sniper_keywords,
    normalize_sniper_keywords,
)
from astrbot_plugin_poe2_market_watch.monitor import MarketMonitorEngine
from astrbot_plugin_poe2_market_watch.streamer_profiles import lookup_streamer_profile


class V111FeatureTests(unittest.TestCase):
    def test_watch_target_empty_streak_and_is_cold_persistence(self):
        t = WatchTarget(account="ColdGuy#1234", empty_streak=COLD_STREAK_THRESHOLD)
        self.assertTrue(t.is_cold)

        restored = WatchTarget.from_dict(t.to_dict())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.empty_streak, COLD_STREAK_THRESHOLD)
        self.assertTrue(restored.is_cold)

        # If target has cached recent listings, it is NOT cold.
        restored.recent_listings = [{"id": "item1"}]
        self.assertFalse(restored.is_cold)

        # Reset for league clears empty_streak.
        restored.reset_for_league("international:NewLeague")
        self.assertEqual(restored.empty_streak, 0)
        self.assertFalse(restored.is_cold)

    def test_select_poll_queue_throttles_recent_cold_targets(self):
        now = datetime.now().astimezone()
        recent_iso = (now - timedelta(seconds=60)).isoformat(timespec="seconds")
        stale_iso = (now - timedelta(seconds=700)).isoformat(timespec="seconds")

        hot = WatchTarget(
            account="HotCrafter#1111",
            enabled=True,
            empty_streak=0,
            last_checked_at=recent_iso,
        )
        cold_recent = WatchTarget(
            account="ColdRecent#2222",
            enabled=True,
            empty_streak=COLD_STREAK_THRESHOLD,
            last_checked_at=recent_iso,
        )
        cold_due = WatchTarget(
            account="ColdDue#3333",
            enabled=True,
            empty_streak=COLD_STREAK_THRESHOLD + 2,
            last_checked_at=stale_iso,
        )
        targets = {t.key: t for t in (hot, cold_recent, cold_due)}

        engine = MarketMonitorEngine(
            client=MagicMock(),
            get_config=lambda _k, d=None: d,
            send_notice=AsyncMock(return_value=True),
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions={},
        )

        queue = asyncio.run(engine._select_poll_queue())
        self.assertIn(hot.key, queue)
        self.assertIn(cold_due.key, queue)
        self.assertNotIn(cold_recent.key, queue)
        # Oldest-checked target (cold_due) comes before hot.
        self.assertEqual(queue[0], cold_due.key)

    def test_record_target_checked_updates_and_resets_empty_streak(self):
        t = WatchTarget(account="Toggle#4444", enabled=True)
        targets = {t.key: t}
        engine = MarketMonitorEngine(
            client=MagicMock(),
            get_config=lambda _k, d=None: d,
            send_notice=AsyncMock(return_value=True),
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions={},
        )

        async def _run():
            for _ in range(COLD_STREAK_THRESHOLD):
                await engine._record_target_checked(
                    t.key, scoped_league="international:Test", query_id="q1", has_items=False
                )
            self.assertEqual(t.empty_streak, COLD_STREAK_THRESHOLD)
            self.assertTrue(t.is_cold)

            await engine._record_target_checked(
                t.key, scoped_league="international:Test", query_id="q2", has_items=True
            )
            self.assertEqual(t.empty_streak, 0)
            self.assertFalse(t.is_cold)

        asyncio.run(_run())

    def test_sniper_keyword_normalization_and_matching(self):
        kws = normalize_sniper_keywords("魔镜, +3 闪电法术\n魔镜；Breach Ring,  ")
        self.assertEqual(kws, ["魔镜", "+3 闪电法术", "Breach Ring"])

        listing = {
            "item_name": "极品裂隙戒指",
            "raw_type": "Breach Ring",
            "rarity_zh": "稀有",
            "mods": ["[P1] +3 闪电法术技能等级", "[S1] 暴击率 +35%"],
        }
        hits = match_sniper_keywords(listing, kws)
        self.assertEqual(hits, ["+3 闪电法术", "Breach Ring"])

        target = WatchTarget(account="Belton#3929", alias="Belton", group="镜子店大佬")
        listing["sniper_hits"] = hits
        listing["price_text"] = "50 神圣石"
        text = format_listing_notification(target, [listing])
        self.assertIn("🎯【狙击命中】", text)
        self.assertIn("🎯 狙击命中：+3 闪电法术 / Breach Ring", text)

    def test_mirror_shop_profiles_registered(self):
        url1, spec1 = lookup_streamer_profile("Singleton#9720")
        self.assertEqual(url1, "https://thesettle.shop/poe2")
        self.assertIn("Settle Shop", spec1)

        url2, spec2 = lookup_streamer_profile("JeNebu#4995")
        self.assertEqual(url2, "https://forbiddentrove.com/poe2")
        self.assertIn("TFT", spec2)

        url3, spec3 = lookup_streamer_profile("Marcarrian#4714")
        self.assertEqual(url3, "https://forbiddentrove.com/poe2")
        self.assertIn("TFT", spec3)


if __name__ == "__main__":
    unittest.main()
