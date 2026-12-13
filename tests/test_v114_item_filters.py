"""Unit tests for v1.14.0 PoE2DB equipment slot taxonomy and multi-mod numeric filters."""

from __future__ import annotations

import json
import unittest

from astrbot_plugin_poe2_market_watch.item_filters import (
    POE2_SLOT_GROUPS,
    compute_slot_counts,
    evaluate_item_mod_filters,
    extract_hot_mod_suggestions,
    infer_item_slot,
    item_matches_slot,
    parse_mod_exclude,
    parse_mod_rules,
)


class V114ItemFiltersTests(unittest.TestCase):
    def test_poe2db_slot_classification_and_group_matching(self):
        samples = [
            ({"item_name": "双灵战弩", "raw_type": "Gemini Crossbow", "rarity_zh": "稀有"}, "crossbow", "two_hand"),
            ({"item_name": "毁灭者之弓", "raw_type": "Warmonger Bow", "rarity_zh": "稀有"}, "bow", "two_hand"),
            ({"item_name": "赤红项链", "raw_type": "Crimson Amulet", "rarity_zh": "稀有"}, "amulet", "accessory"),
            ({"item_name": "土罐遗物", "raw_type": "Amphora Relic", "rarity_zh": "魔法"}, "relic", "misc"),
            ({"item_name": "失落的红玉", "raw_type": "Time-Lost Ruby", "rarity_zh": "稀有"}, "jewel", "misc"),
            ({"item_name": "裂隙节杖", "raw_type": "Crackling Quarterstaff", "rarity_zh": "稀有"}, "quarterstaff", "two_hand"),
            ({"item_name": "苍白魔符", "raw_type": "Feral Talisman", "rarity_zh": "稀有"}, "talisman", "two_hand"),
            ({"item_name": "狂热法杖", "raw_type": "Attuned Wand", "rarity_zh": "稀有"}, "wand", "one_hand"),
            ({"item_name": "先驱石板", "raw_type": "Precursor Tablet", "rarity_zh": "魔法"}, "tablet", "misc"),
            ({"item_name": "引路石 (15阶)", "raw_type": "Waystone", "rarity_zh": "稀有"}, "waystone", "misc"),
        ]
        for item, expected_slot, expected_group in samples:
            self.assertEqual(infer_item_slot(item), expected_slot, item)
            self.assertTrue(item_matches_slot(item, expected_slot))
            self.assertTrue(item_matches_slot(item, expected_group))
            self.assertFalse(item_matches_slot(item, "boots"))

        counts = compute_slot_counts([s[0] for s in samples])
        self.assertEqual(counts["two_hand"], 4)
        self.assertEqual(counts["misc"], 4)
        self.assertEqual(counts["one_hand"], 1)
        self.assertEqual(counts["accessory"], 1)
        self.assertGreaterEqual(len(POE2_SLOT_GROUPS), 6)

    def test_multi_mod_and_or_numeric_kind_and_exclude(self):
        amulet = {
            "item_name": "赤红项链",
            "rarity_zh": "稀有",
            "corrupted": False,
            "mods": [
                "[基底] 生命每秒再生 2.4",
                "[P1] 能量护盾上限提高 28%",
                "[P3] +80 生命上限",
                "[S1] 所有法术技能等级 +3",
                "[S2] 暴击伤害提高 21%",
            ],
        }
        # AND mode with kind + numeric min threshold
        rules_ok = parse_mod_rules(
            json.dumps(
                [
                    {"text": "法术技能等级", "min": 3, "kind": "t1"},
                    {"text": "生命上限", "min": 70, "kind": "prefix"},
                ]
            )
        )
        ok, idxs = evaluate_item_mod_filters(amulet, mod_rules=rules_ok, mod_mode="and")
        self.assertTrue(ok)
        self.assertEqual(idxs, [2, 3])

        # Fails when numeric min is higher than roll
        rules_too_high = parse_mod_rules([{"text": "法术技能等级", "min": 4}])
        ok2, _ = evaluate_item_mod_filters(amulet, mod_rules=rules_too_high, mod_mode="and")
        self.assertFalse(ok2)

        # OR mode passes when at least one rule matches
        rules_or = parse_mod_rules([{"text": "移动速度", "min": 30}, {"text": "暴击伤害", "min": 20}])
        ok3, idxs3 = evaluate_item_mod_filters(amulet, mod_rules=rules_or, mod_mode="or")
        self.assertTrue(ok3)
        self.assertEqual(idxs3, [4])

        # Exclude blocks matching mod or corrupted item
        ok4, _ = evaluate_item_mod_filters(
            amulet, mod_rules=rules_ok, mod_mode="and", mod_exclude=parse_mod_exclude("能量护盾")
        )
        self.assertFalse(ok4)

        corrupted_amulet = dict(amulet, corrupted=True)
        ok5, _ = evaluate_item_mod_filters(
            corrupted_amulet, mod_rules=[], mod_mode="and", mod_exclude=parse_mod_exclude("已腐化")
        )
        self.assertFalse(ok5)

    def test_hot_mod_suggestions_rank_most_frequent(self):
        items = [
            {"mods": ["[P1] 物理伤害提高 150%", "[S1] 攻击速度提高 20%"]},
            {"mods": ["[P2] 物理伤害提高 120%", "[S2] 暴击率提高 4%"]},
            {"mods": ["[P1] 物理伤害提高 160%", "[S1] 攻击速度提高 25%"]},
        ]
        hot = extract_hot_mod_suggestions(items, limit=5)
        self.assertEqual(hot[0]["text"], "物理伤害提高")
        self.assertEqual(hot[0]["count"], 3)
        self.assertEqual(hot[1]["text"], "攻击速度提高")
        self.assertEqual(hot[1]["count"], 2)


if __name__ == "__main__":
    unittest.main()
