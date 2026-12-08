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
from astrbot_plugin_poe2_market_watch.poe2_client import (
    LeagueContext,
    Poe2TradeClient,
    TradeApiError,
)
from astrbot_plugin_poe2_market_watch.localization import ExchangeRates
from astrbot_plugin_poe2_market_watch.rate_limiter import TradeRateLimiter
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

    def test_resolve_league_prefers_ggg_official_over_stale_poe2scout(self):
        import json

        class FakeContent:
            def __init__(self, payload_bytes: bytes) -> None:
                self._b = payload_bytes

            async def read(self, _n: int = -1) -> bytes:
                return self._b

        class FakeResp:
            def __init__(self, payload: object, status: int = 200) -> None:
                self.status = status
                self._payload = payload
                self.content = FakeContent(json.dumps(payload).encode("utf-8"))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, content_type=None):
                return self._payload

        class FakeSession:
            closed = False

            def get(self, url: str, **_kwargs):
                if "trade2/data/leagues" in url:
                    return FakeResp(
                        {
                            "result": [
                                {"id": "Standard", "realm": "poe2"},
                                {"id": "Hardcore", "realm": "poe2"},
                            ]
                        }
                    )
                return FakeResp(
                    [
                        {
                            "Value": "Forbidden Rites",
                            "IsCurrent": True,
                            "DivinePrice": 292.7,
                            "ChaosDivinePrice": 10.6,
                        },
                        {
                            "Value": "Standard",
                            "IsCurrent": False,
                            "DivinePrice": 1461.66,
                            "ChaosDivinePrice": 6.89,
                        },
                    ]
                )

        async def _run():
            client = Poe2TradeClient(rate_limiter=TradeRateLimiter(), region="international")
            fake_session = FakeSession()
            client._ensure_session = AsyncMock(return_value=fake_session)  # type: ignore[method-assign]
            ctx = await client.resolve_league_context(force_refresh=True)
            self.assertEqual(ctx.league, "Standard")
            self.assertEqual(ctx.source, "ggg_official")
            self.assertAlmostEqual(ctx.rates.divine_in_exalted, 1461.66, places=2)
            self.assertAlmostEqual(ctx.rates.divine_in_chaos, 6.89, places=2)

        asyncio.run(_run())

    def test_poll_target_auto_recovers_from_invalid_query_on_league_end(self):
        t = WatchTarget(account="Belton#3929", alias="Belton", enabled=True)
        targets = {t.key: t}
        calls: list[str] = []

        class FakeClient:
            region = "international"

            def update_network_config(self, *_a, **_kw):
                pass

            async def refresh_zh_stats_if_needed(self):
                pass

            async def resolve_league_context(self, **_kw):
                return LeagueContext(
                    league="Standard",
                    rates=ExchangeRates(divine_in_exalted=1460.0),
                    region="international",
                    source="ggg_official",
                )

            async def search_account_listings(self, league: str, _account: str, **_kw):
                calls.append(league)
                if league == "Forbidden Rites":
                    raise TradeApiError("Invalid query", status_code=400)
                return "q_std_1", ["id1"], 1

            async def fetch_listings(self, *_a, **_kw):
                return []

        engine = MarketMonitorEngine(
            client=FakeClient(),  # type: ignore[arg-type]
            get_config=lambda k, d=None: False if k == "require_user_session" else d,
            send_notice=AsyncMock(return_value=True),
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions={},
        )
        stale_ctx = LeagueContext(
            league="Forbidden Rites",
            rates=ExchangeRates(divine_in_exalted=300.0),
            region="international",
        )

        qid = asyncio.run(engine.poll_target(t.key, ctx=stale_ctx))
        self.assertEqual(qid, "q_std_1")
        self.assertEqual(calls, ["Forbidden Rites", "Standard"])
        self.assertIsNone(t.last_error)
        self.assertEqual(t.league_name, "international:Standard")


if __name__ == "__main__":
    unittest.main()
