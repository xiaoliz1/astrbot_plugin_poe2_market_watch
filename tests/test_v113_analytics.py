"""Unit tests for v1.13.0 live market selection analytics and crafting insights."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_poe2_market_watch.admin_api import MarketAdminService
from astrbot_plugin_poe2_market_watch.analytics import (
    build_market_analytics,
    build_seller_volume_ranking,
    format_analytics_text_report,
    format_seller_ranking_text,
    infer_item_category,
    normalize_mod_template,
)
from astrbot_plugin_poe2_market_watch.localization import ExchangeRates
from astrbot_plugin_poe2_market_watch.models import WatchTarget
from astrbot_plugin_poe2_market_watch.poe2_client import (
    build_account_search_payload,
    build_item_trade_search_url,
)
from astrbot_plugin_poe2_market_watch.streamer_profiles import build_poeninja_profile_url


class AnalyticsTests(unittest.TestCase):
    def test_category_inference_and_mod_template_normalization(self):
        self.assertEqual(
            infer_item_category({"item_name": "灭天者之弓", "raw_type": "Obliterator Bow", "rarity_zh": "稀有"}),
            "弓",
        )
        self.assertEqual(
            infer_item_category({"item_name": "瓦尔巴盾", "raw_type": "Tower Shield", "rarity_zh": "稀有"}),
            "盾牌",
        )
        self.assertEqual(
            infer_item_category({"item_name": "裂隙戒指", "raw_type": "Breach Ring", "rarity_zh": "稀有"}),
            "戒指",
        )
        self.assertEqual(
            infer_item_category({"item_name": "弯曲战铠", "raw_type": "Vaal Regalia", "rarity_zh": "稀有"}),
            "胸甲",
        )

        self.assertEqual(
            normalize_mod_template("[P1] 物理伤害提高 152%"),
            "物理伤害提高 #",
        )
        self.assertEqual(
            normalize_mod_template("[亵渎] 可以有 1 个额外工艺插槽"),
            "[亵渎] 可以有 # 个额外工艺插槽",
        )
        self.assertEqual(
            normalize_mod_template("[S1] +3 所有法术技能等级"),
            "+3 所有法术技能等级",
        )

    def test_build_market_analytics_aggregates_bases_speed_and_hot_mods(self):
        t1 = WatchTarget(
            account="Nutellakeks#0252",
            alias="Sami",
            group="做装大佬",
            recent_listings=[
                {
                    "id": "a1",
                    "item_name": "灭天者之弓",
                    "raw_type": "Obliterator Bow",
                    "rarity_zh": "稀有",
                    "ilvl": 82,
                    "price_amount": 20.0,
                    "price_currency": "divine",
                    "divine_value": 20.0,
                    "mods": ["[P1] 物理伤害提高 152%", "[亵渎] 可以有 1 个额外工艺插槽"],
                },
                {
                    "id": "u1",
                    "item_name": "浮华 · 宝钻",
                    "raw_type": "Diamond",
                    "rarity_zh": "传奇",
                    "price_amount": 50.0,
                    "price_currency": "divine",
                    "divine_value": 50.0,
                    "mods": [],
                },
            ],
            sold_listings=[
                {
                    "id": "s1",
                    "item_name": "灭天者之弓",
                    "raw_type": "Obliterator Bow",
                    "rarity_zh": "稀有",
                    "ilvl": 82,
                    "price_amount": 25.0,
                    "price_currency": "divine",
                    "divine_value": 25.0,
                    "sale_status": "sold",
                    "sale_confidence": "high",
                    "duration_seconds": 1200,
                    "duration_text": "20分钟",
                    "mods": ["[P1] 物理伤害提高 160%", "[亵渎] 可以有 1 个额外工艺插槽"],
                },
                {
                    "id": "s2",
                    "item_name": "灭天者之弓",
                    "raw_type": "Obliterator Bow",
                    "rarity_zh": "稀有",
                    "ilvl": 82,
                    "price_amount": 35.0,
                    "price_currency": "divine",
                    "divine_value": 35.0,
                    "sale_status": "sold",
                    "sale_confidence": "high",
                    "duration_seconds": 1800,
                    "duration_text": "30分钟",
                    "mods": ["[P1] 物理伤害提高 145%", "[S1] 攻击速度提高 12%"],
                },
                {
                    "id": "s3",
                    "item_name": "瓦尔巴盾",
                    "raw_type": "Vaal Tower Shield",
                    "rarity_zh": "稀有",
                    "ilvl": 80,
                    "price_amount": 4.0,
                    "price_currency": "divine",
                    "divine_value": 4.0,
                    "sale_status": "sold",
                    "sale_confidence": "high",
                    "duration_seconds": 600,
                    "duration_text": "10分钟",
                    "mods": ["[P1] +235 护甲"],
                },
                {
                    "id": "r1",
                    "item_name": "改价重挂测试",
                    "raw_type": "Breach Ring",
                    "rarity_zh": "稀有",
                    "price_amount": 10.0,
                    "price_currency": "divine",
                    "divine_value": 10.0,
                    "sale_status": "relisted",
                    "duration_seconds": 300,
                },
            ],
        )

        # Craftable-only excludes Unique u1 and relisted r1!
        data = build_market_analytics(
            [t1], rates=ExchangeRates(divine_in_exalted=900.0), craftable_only=True
        )
        self.assertEqual(data["summary"]["total_listed"], 1)
        self.assertEqual(data["summary"]["total_sold"], 3)
        self.assertEqual(data["summary"]["total_fast_sold"], 3)
        self.assertEqual(data["summary"]["sell_through_pct"], 75.0)

        # Top sold base is Obliterator Bow (2 sold, avg 30D)
        self.assertEqual(data["top_sold_bases"][0]["category"], "弓")
        self.assertEqual(data["top_sold_bases"][0]["sold_count"], 2)
        self.assertEqual(data["top_sold_bases"][0]["avg_sold_divine"], 30.0)
        self.assertIn("物理伤害提高 #", data["top_sold_bases"][0]["top_mods"])

        # Fastest base is Vaal Tower Shield (10 min avg)
        self.assertEqual(data["fastest_bases"][0]["category"], "盾牌")
        self.assertEqual(data["fastest_bases"][0]["avg_duration_text"], "10分钟")

        # Text report renders cleanly
        report = format_analytics_text_report(data, league="Conquerors of Wraeclast")
        self.assertIn("灭天者之弓", report)
        self.assertIn("瓦尔巴盾", report)
        self.assertIn("Conquerors of Wraeclast", report)

        # Test MarketAdminService.get_analytics integration
        class FakeEngine:
            current_rates = ExchangeRates(divine_in_exalted=900.0)
            current_league = "Conquerors of Wraeclast"

        class FakePlugin:
            def __init__(self) -> None:
                self._targets = {t1.key: t1}
                self._state_lock = asyncio.Lock()
                self._engine = FakeEngine()

            async def _ensure_state_loaded(self):
                pass

        svc = MarketAdminService(FakePlugin())
        api_res = asyncio.run(svc.get_analytics(min_divine=10.0))
        # min_divine=10 excludes the 4D shield!
        self.assertEqual(api_res["summary"]["total_sold"], 2)
        self.assertIn("text_report", api_res)

    def test_build_item_trade_search_url_pinpoints_item(self):
        import json
        from urllib.parse import parse_qs, unquote, urlsplit

        # Account search payload includes stats group
        acc_payload = build_account_search_payload("Nutellakeks#0252")
        self.assertIn("stats", acc_payload["query"])

        # Rare item: uses type + account + ilvl, does NOT pass random rare name
        rare_url = build_item_trade_search_url(
            "Conquerors of Wraeclast",
            {
                "account": "Nutellakeks#0252",
                "raw_name": "Bramble Breeze",
                "raw_type": "Obliterator Bow",
                "rarity_zh": "稀有",
                "ilvl": 80,
                "corrupted": False,
            },
        )
        self.assertTrue(
            rare_url.startswith(
                "https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast?q="
            )
        )
        q_data = json.loads(unquote(parse_qs(urlsplit(rare_url).query)["q"][0]))
        self.assertEqual(q_data["query"]["type"], "Obliterator Bow")
        self.assertNotIn("name", q_data["query"])
        self.assertEqual(
            q_data["query"]["filters"]["trade_filters"]["filters"]["account"]["input"],
            "Nutellakeks#0252",
        )
        self.assertEqual(
            q_data["query"]["filters"]["misc_filters"]["filters"]["ilvl"],
            {"min": 80, "max": 80},
        )
        self.assertEqual(q_data["sort"], {"indexed": "desc"})

        # Unique corrupted item: includes BOTH name and type + corrupted=true
        uniq_url = build_item_trade_search_url(
            "Conquerors of Wraeclast",
            {
                "account": "Belton#3929",
                "raw_name": "The Adorned",
                "raw_type": "Diamond",
                "rarity_zh": "传奇",
                "ilvl": 82,
                "corrupted": True,
            },
        )
        uq_data = json.loads(unquote(parse_qs(urlsplit(uniq_url).query)["q"][0]))
        self.assertEqual(uq_data["query"]["name"], "The Adorned")
        self.assertEqual(uq_data["query"]["type"], "Diamond")
        self.assertEqual(
            uq_data["query"]["filters"]["misc_filters"]["filters"]["corrupted"],
            {"option": "true"},
        )

    def test_seller_volume_ranking_and_poeninja_profile_url(self):
        self.assertEqual(
            build_poeninja_profile_url("Belton#3929"),
            "https://poe.ninja/poe2/profile/Belton-3929",
        )
        self.assertEqual(build_poeninja_profile_url("锦鲤#2050", region="cn"), "")

        t_high = WatchTarget(
            account="Belton#3929",
            alias="Belton",
            group="做装大佬",
            market_total=45,
            total_sold=3,
            recent_listings=[
                {"id": "1", "item_name": "弓", "raw_type": "Obliterator Bow", "price_amount": 10.0, "price_currency": "divine"},
                {"id": "2", "item_name": "宝钻", "raw_type": "Diamond", "price_amount": 1.0, "price_currency": "mirror"},
                {"id": "3", "item_name": "戒", "raw_type": "Breach Ring", "price_amount": 10.0, "price_currency": "exalted"},
            ],
            sold_listings=[
                {"id": "s1", "item_name": "弓", "raw_type": "Obliterator Bow", "price_amount": 15.0, "price_currency": "divine", "sale_status": "sold"},
            ],
        )
        t_low = WatchTarget(
            account="CheapGuy#1111",
            alias="CheapGuy",
            group="默认分组",
            market_total=12,
            recent_listings=[
                {"id": "c1", "item_name": "戒", "raw_type": "Gold Ring", "price_amount": 5.0, "price_currency": "exalted"},
            ],
        )
        # market_total persists through to_dict/from_dict
        restored = WatchTarget.from_dict(t_high.to_dict())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.market_total, 45)

        rows = build_seller_volume_ranking(
            [t_low, t_high],
            rates=ExchangeRates(divine_in_exalted=900.0),
            price_threshold_divine=1.0,
        )
        # Belton has 2 items >= 1D (10D + 1 Mirror), CheapGuy has 0
        self.assertEqual(rows[0]["alias"], "Belton")
        self.assertEqual(rows[0]["market_total"], 45)
        self.assertEqual(rows[0]["cached_listed"], 3)
        self.assertEqual(rows[0]["listed_high_count"], 2)
        self.assertEqual(rows[0]["sold_high_count"], 1)
        self.assertEqual(rows[0]["ninja_url"], "https://poe.ninja/poe2/profile/Belton-3929")
        self.assertEqual(rows[1]["listed_high_count"], 0)

        txt = format_seller_ranking_text(rows, threshold_div=1.0, league="Conquerors of Wraeclast")
        self.assertIn("Belton", txt)
        self.assertIn("总挂45", txt)
        self.assertIn("≥1D: 2件", txt)


if __name__ == "__main__":
    unittest.main()
