"""Unit tests for v1.12.0 inferred sold tracking, 4 anti-false-positive guards, and sold API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_poe2_market_watch.admin_api import MarketAdminService
from astrbot_plugin_poe2_market_watch.localization import ExchangeRates
from astrbot_plugin_poe2_market_watch.models import (
    ChatSubscription,
    WatchTarget,
    format_duration_zh,
)
from astrbot_plugin_poe2_market_watch.monitor import MarketMonitorEngine
from astrbot_plugin_poe2_market_watch.poe2_client import (
    LeagueContext,
    Poe2TradeClient,
    TradeApiError,
)
from astrbot_plugin_poe2_market_watch.rate_limiter import TradeRateLimiter


def _make_item(
    item_id: str,
    *,
    name: str = "极品裂隙戒指",
    raw_name: str = "Storm Band",
    raw_type: str = "Breach Ring",
    ilvl: int = 82,
    price_amount: float = 15.0,
    price_currency: str = "divine",
    method: str = "市集直购",
    indexed_iso: str = "",
    mods: list[str] | None = None,
) -> dict:
    return {
        "id": item_id,
        "account": "Belton#3929",
        "alias": "Belton",
        "group": "做装大佬",
        "region": "international",
        "league": "Standard",
        "query_id": "q1",
        "item_name": name,
        "raw_name": raw_name,
        "raw_type": raw_type,
        "rarity_emoji": "🟡",
        "rarity_zh": "稀有",
        "ilvl": ilvl,
        "corrupted": False,
        "price_amount": price_amount,
        "price_currency": price_currency,
        "price_text": f"{int(price_amount)} 神圣石",
        "divine_value": price_amount,
        "indexed": indexed_iso
        or (datetime.now(timezone.utc) - timedelta(minutes=18)).isoformat().replace("+00:00", "Z"),
        "method": method,
        "mods": mods or ["[P1] +3 闪电法术技能", "[S1] 暴击率 +35%", "[S1] 施法速度 +24%"],
    }


class SoldTrackingTests(unittest.TestCase):
    def test_format_duration_zh(self):
        self.assertEqual(format_duration_zh(30), "<1分钟")
        self.assertEqual(format_duration_zh(18 * 60), "18分钟")
        self.assertEqual(format_duration_zh(2 * 3600 + 15 * 60), "2小时15分")
        self.assertEqual(format_duration_zh(26 * 3600), "1天2小时")

    def test_two_poll_confirmation_and_jitter_recovery(self):
        t = WatchTarget(
            account="Belton#3929",
            alias="Belton",
            baseline_ready=True,
            recent_listings=[_make_item("id1"), _make_item("id2", name="法杖", raw_type="Wand")],
        )
        engine = MarketMonitorEngine(
            client=MagicMock(),
            get_config=lambda _k, d=None: d,
            send_notice=AsyncMock(return_value=True),
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets={t.key: t},
            subscriptions={},
        )
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # Poll 1: id1 disappears -> streak=1, NOT confirmed sold yet
        sold1 = engine._detect_disappearances_locked(
            target=t, all_current_ids=["id2"], total_count=1, newly_fetched_items=[], now_iso=now_iso
        )
        self.assertEqual(sold1, [])
        self.assertEqual(t.missing_streaks.get("id1"), 1)
        self.assertEqual(t.total_sold, 0)

        # Jitter test: if id1 reappears, streak resets
        sold_back = engine._detect_disappearances_locked(
            target=t, all_current_ids=["id1", "id2"], total_count=2, newly_fetched_items=[], now_iso=now_iso
        )
        self.assertEqual(sold_back, [])
        self.assertNotIn("id1", t.missing_streaks)

        # Now disappear for 2 consecutive polls -> confirmed high-confidence sold!
        engine._detect_disappearances_locked(
            target=t, all_current_ids=["id2"], total_count=1, newly_fetched_items=[], now_iso=now_iso
        )
        sold2 = engine._detect_disappearances_locked(
            target=t, all_current_ids=["id2"], total_count=1, newly_fetched_items=[], now_iso=now_iso
        )
        self.assertEqual(len(sold2), 1)
        self.assertEqual(sold2[0]["sale_status"], "sold")
        self.assertEqual(sold2[0]["sale_confidence"], "high")
        self.assertIsNotNone(sold2[0]["duration_seconds"])
        self.assertEqual(t.total_sold, 1)
        self.assertEqual([x["id"] for x in t.recent_listings], ["id2"])
        self.assertEqual([x["id"] for x in t.sold_listings], ["id1"])

        # Serialization roundtrip keeps sold_listings & total_sold
        restored = WatchTarget.from_dict(t.to_dict())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.total_sold, 1)
        self.assertEqual(len(restored.sold_listings), 1)

    def test_relist_bulk_delist_and_truncation_guards(self):
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        old_idx = (now_dt - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        new_idx = (now_dt - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")

        # 1. Relist guard: same base/ilvl/mods relisted at lower price -> relisted, NOT sold
        t_relist = WatchTarget(
            account="Relister#1111",
            baseline_ready=True,
            recent_listings=[
                _make_item("old_ring", price_amount=10.0, indexed_iso=old_idx),
                _make_item("keep1", name="Other", raw_name="Other", raw_type="Bow"),
            ],
        )
        engine = MarketMonitorEngine(
            client=MagicMock(),
            get_config=lambda _k, d=None: d,
            send_notice=AsyncMock(return_value=True),
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets={t_relist.key: t_relist},
            subscriptions={},
        )
        new_ring = _make_item("new_ring", price_amount=8.0, indexed_iso=new_idx)
        engine._detect_disappearances_locked(
            target=t_relist, all_current_ids=["keep1", "new_ring"], total_count=2, newly_fetched_items=[new_ring], now_iso=now_iso
        )
        sold = engine._detect_disappearances_locked(
            target=t_relist, all_current_ids=["keep1", "new_ring"], total_count=2, newly_fetched_items=[new_ring], now_iso=now_iso
        )
        self.assertEqual(sold, [])
        self.assertEqual(t_relist.total_sold, 0)
        self.assertEqual(t_relist.sold_listings[0]["sale_status"], "relisted")
        self.assertEqual(t_relist.sold_listings[0]["relist_price_text"], "8 神圣石")

        # 2. Bulk delist guard: 5 items vanish at once -> delisted, NOT sold
        t_bulk = WatchTarget(
            account="BulkOff#2222",
            baseline_ready=True,
            recent_listings=[_make_item(f"b{i}", name=f"Item{i}", raw_name=f"N{i}") for i in range(6)],
        )
        for _ in range(2):
            sold_b = engine._detect_disappearances_locked(
                target=t_bulk, all_current_ids=["b5"], total_count=1, newly_fetched_items=[], now_iso=now_iso
            )
        self.assertEqual(sold_b, [])
        self.assertEqual(t_bulk.total_sold, 0)
        self.assertTrue(all(x["sale_status"] == "delisted" for x in t_bulk.sold_listings))

        # 3. Truncation guard: total_count > len(all_current_ids) -> skipped completely
        t_trunc = WatchTarget(
            account="HugeShop#3333",
            baseline_ready=True,
            recent_listings=[_make_item("old_pushed_out")],
        )
        for _ in range(3):
            sold_t = engine._detect_disappearances_locked(
                target=t_trunc,
                all_current_ids=[f"x{i}" for i in range(100)],
                total_count=150,
                newly_fetched_items=[],
                now_iso=now_iso,
            )
        self.assertEqual(sold_t, [])
        self.assertEqual(len(t_trunc.sold_listings), 0)

    def test_fast_sell_qq_alert_and_sold_leaderboard_api(self):
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        fast_item = _make_item(
            "fast_1",
            name="镜子级电杖",
            price_amount=35.0,
            indexed_iso=(now_dt - timedelta(minutes=12)).isoformat().replace("+00:00", "Z"),
        )
        slow_item = _make_item(
            "slow_1",
            name="慢卖护甲",
            raw_name="Slow Plate",
            raw_type="Body Armour",
            price_amount=5.0,
            indexed_iso=(now_dt - timedelta(hours=10)).isoformat().replace("+00:00", "Z"),
        )
        t = WatchTarget(
            account="Belton#3929",
            alias="Belton",
            group="做装大佬",
            baseline_ready=True,
            recent_listings=[fast_item, slow_item, _make_item("keep_9", raw_name="Keep", raw_type="Quiver")],
        )
        sub = ChatSubscription(umo="qq:group:12345", subscribe_all=True)
        notices: list[str] = []

        async def _fake_send(_umo, text, _imgs, _png, fallback):
            notices.append(fallback or text)
            return True

        cfg = {
            "fast_sell_alert_enabled": True,
            "fast_sell_min_divine": 10.0,
            "fast_sell_max_minutes": 120,
            "card_image_enabled": False,
        }
        engine = MarketMonitorEngine(
            client=MagicMock(),
            get_config=lambda k, d=None: cfg.get(k, d),
            send_notice=_fake_send,
            persist_state=AsyncMock(return_value=True),
            state_lock=asyncio.Lock(),
            targets={t.key: t},
            subscriptions={sub.umo: sub},
        )
        ctx = LeagueContext(
            league="Standard",
            rates=ExchangeRates(divine_in_exalted=900.0),
            region="international",
        )

        async def _run():
            # Poll 1 & Poll 2: both fast_1 and slow_1 vanish (2 of 3 items -> active_pool=3 < 4 so not bulk)
            await engine._record_target_checked(
                t.key, scoped_league="international:Standard", query_id="q1", has_items=True,
                all_current_ids=["keep_9"], total_count=1, ctx=ctx,
            )
            await engine._record_target_checked(
                t.key, scoped_league="international:Standard", query_id="q2", has_items=True,
                all_current_ids=["keep_9"], total_count=1, ctx=ctx,
            )
            # Only fast_1 (>=10D and <=120m) triggers QQ fast-sell alert!
            self.assertEqual(len(notices), 1)
            self.assertIn("🔥爆款秒卖", notices[0])
            self.assertIn("镜子级电杖", notices[0])
            self.assertNotIn("慢卖护甲", notices[0])

            # Test MarketAdminService.get_sold_feed sorting & stats
            class FakePlugin:
                def __init__(self) -> None:
                    self._targets = {t.key: t}
                    self._subscriptions = {sub.umo: sub}
                    self._state_lock = asyncio.Lock()
                    self._engine = engine
                    self._sniper_keywords = []

                async def _ensure_state_loaded(self):
                    pass

            svc = MarketAdminService(FakePlugin())
            res = await svc.get_sold_feed(sort="duration_asc")
            self.assertEqual(res["total"], 2)
            self.assertEqual(res["items"][0]["id"], "fast_1")
            self.assertEqual(res["stats"]["total_sold"], 2)
            self.assertEqual(res["stats"]["fast_sell_count"], 1)
            self.assertEqual(res["stats"]["top_divine"], 35.0)

            res_fast = await svc.get_sold_feed(fast_only=True)
            self.assertEqual(res_fast["total"], 1)
            self.assertEqual(res_fast["items"][0]["id"], "fast_1")

            targets_serialized = await svc.list_targets()
            self.assertEqual(targets_serialized[0]["total_sold"], 2)
            self.assertEqual(targets_serialized[0]["avg_sold_divine"], 20.0)

        asyncio.run(_run())

    def test_search_retries_on_transient_tls_reset_and_hints_on_persistent_failure(self):
        import json

        class FakeResp:
            status = 200
            headers = {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def text(self):
                return json.dumps({"id": "q_ok", "result": ["item1"], "total": 1})

        class FlakySession:
            def __init__(self, fail_times: int) -> None:
                self.fail_times = fail_times
                self.calls = 0
                self.closed = False

            def post(self, *_a, **_kw):
                self.calls += 1
                if self.calls <= self.fail_times:
                    raise ConnectionResetError(
                        "Cannot connect to host www.pathofexile.com:443 ssl:default [Connection reset by peer]"
                    )
                return FakeResp()

            async def close(self):
                self.closed = True

        async def _run():
            # 1. Fails once with Connection reset by peer, then succeeds on retry!
            client = Poe2TradeClient(rate_limiter=TradeRateLimiter(), region="international")
            flaky = FlakySession(fail_times=1)
            client._ensure_session = AsyncMock(return_value=flaky)  # type: ignore[method-assign]
            client._reset_session = AsyncMock()  # type: ignore[method-assign]

            orig_sleep = asyncio.sleep
            asyncio.sleep = AsyncMock()  # type: ignore[assignment]
            try:
                qid, ids, total = await client.search_account_listings("Conquerors of Wraeclast", "Belton#3929")
                self.assertEqual(qid, "q_ok")
                self.assertEqual(ids, ["item1"])
                self.assertEqual(total, 1)
                self.assertEqual(flaky.calls, 2)
                self.assertEqual(client._reset_session.await_count, 1)

                # 2. Fails all 3 attempts -> raises clear actionable Chinese hint about proxy_url!
                always_fail = FlakySession(fail_times=5)
                client._ensure_session = AsyncMock(return_value=always_fail)  # type: ignore[method-assign]
                with self.assertRaises(TradeApiError) as ctx_err:
                    await client.search_account_listings("Conquerors of Wraeclast", "Belton#3929")
                self.assertIn("proxy_url", str(ctx_err.exception))
                self.assertEqual(always_fail.calls, 3)
            finally:
                asyncio.sleep = orig_sleep  # type: ignore[assignment]

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
