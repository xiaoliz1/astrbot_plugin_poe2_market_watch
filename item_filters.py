"""PoE2DB-aligned equipment slot classification and multi-mod numeric filtering."""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

# PoE2DB equipment taxonomy (group -> ordered list of (slot_id, label_zh)).
POE2_SLOT_GROUPS: list[dict[str, Any]] = [
    {
        "id": "one_hand",
        "label": "单手武器",
        "slots": [
            {"id": "claw", "label": "爪类"},
            {"id": "dagger", "label": "匕首"},
            {"id": "wand", "label": "法杖"},
            {"id": "one_hand_sword", "label": "单手剑"},
            {"id": "one_hand_axe", "label": "单手斧"},
            {"id": "one_hand_mace", "label": "单手锤"},
            {"id": "sceptre", "label": "权杖"},
            {"id": "spear", "label": "战矛"},
            {"id": "flail", "label": "连枷"},
        ],
    },
    {
        "id": "two_hand",
        "label": "双手武器",
        "slots": [
            {"id": "bow", "label": "弓类"},
            {"id": "staff", "label": "长杖"},
            {"id": "two_hand_sword", "label": "双手剑"},
            {"id": "two_hand_axe", "label": "双手斧"},
            {"id": "two_hand_mace", "label": "双手锤"},
            {"id": "quarterstaff", "label": "节杖"},
            {"id": "crossbow", "label": "战弩"},
            {"id": "trap", "label": "陷阱"},
            {"id": "talisman", "label": "魔符"},
        ],
    },
    {
        "id": "accessory",
        "label": "饰品",
        "slots": [
            {"id": "amulet", "label": "项链"},
            {"id": "ring", "label": "戒指"},
            {"id": "belt", "label": "腰带"},
        ],
    },
    {
        "id": "armour",
        "label": "防具",
        "slots": [
            {"id": "gloves", "label": "手套"},
            {"id": "boots", "label": "鞋子"},
            {"id": "body_armour", "label": "护甲"},
            {"id": "helmet", "label": "头盔"},
        ],
    },
    {
        "id": "offhand",
        "label": "副手",
        "slots": [
            {"id": "quiver", "label": "箭袋"},
            {"id": "shield", "label": "盾牌"},
            {"id": "focus", "label": "法器"},
        ],
    },
    {
        "id": "misc",
        "label": "其他",
        "slots": [
            {"id": "jewel", "label": "珠宝"},
            {"id": "flask", "label": "药剂"},
            {"id": "relic", "label": "遗物"},
            {"id": "tablet", "label": "石板"},
            {"id": "waystone", "label": "引路石"},
        ],
    },
]

SLOT_GROUP_TO_CHILDREN: dict[str, set[str]] = {
    grp["id"]: {s["id"] for s in grp["slots"]} for grp in POE2_SLOT_GROUPS
}
VALID_SLOT_IDS: set[str] = set(SLOT_GROUP_TO_CHILDREN.keys()) | {
    s["id"] for grp in POE2_SLOT_GROUPS for s in grp["slots"]
}
SLOT_LABELS: dict[str, str] = {grp["id"]: grp["label"] for grp in POE2_SLOT_GROUPS}
for _grp in POE2_SLOT_GROUPS:
    for _s in _grp["slots"]:
        SLOT_LABELS[_s["id"]] = _s["label"]

# Detection rules ordered strictly from most specific to most general.
_SLOT_MATCH_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("quiver", ("quiver", "箭袋")),
    ("crossbow", ("crossbow", "战弩", "十字弓", "重弩", "手弩", "双灵战弩", "弩")),
    ("bow", ("bow", "短弓", "长弓", "反曲弓", "双弦弓", "之弓", "弓")),
    ("quarterstaff", ("quarterstaff", "节杖", "战杖", "细杖", "长棍", "裂隙节杖")),
    ("wand", ("wand", "法杖", "魔杖", "魔棒")),
    ("sceptre", ("sceptre", "权杖")),
    ("staff", ("staff", "长杖", "法棍")),
    ("spear", ("spear", "战矛", "长矛", "飞矛", "长枪", "短矛", "投矛")),
    ("flail", ("flail", "连枷", "链锤", "流星锤")),
    ("claw", ("claw", "爪", "利爪")),
    ("dagger", ("dagger", "匕首", "短刃", "刺刃")),
    ("trap", ("trap", "陷阱")),
    ("talisman", ("talisman", "魔符")),
    ("two_hand_mace", ("greatclub", "greathammer", "maul", "two hand mace", "双手锤", "巨锤", "大锤", "重槌", "战槌")),
    ("one_hand_mace", ("mace", "club", "hammer", "smithing hammer", "单手锤", "战锤", "重锤", "铁锤", "木棒", "锤")),
    ("two_hand_sword", ("greatsword", "claymore", "two hand sword", "双手剑", "巨剑", "大剑")),
    ("one_hand_sword", ("sword", "rapier", "sabre", "scimitar", "单手剑", "长剑", "短剑", "刺剑", "弯刀", "剑")),
    ("two_hand_axe", ("greataxe", "battleaxe", "halberd", "two hand axe", "双手斧", "巨斧", "大斧", "长斧")),
    ("one_hand_axe", ("axe", "hatchet", "cleaver", "tomahawk", "单手斧", "战斧", "手斧", "劈斧", "斧")),
    ("focus", ("focus", "法器", "聚能器", "法球", "法典")),
    ("shield", ("shield", "buckler", "targe", "crest shield", "塔盾", "圆盾", "巴盾", "轻盾", "盾")),
    ("amulet", ("amulet", "项链", "护身符", "坠饰", "颈链")),
    ("ring", ("ring", "戒指", "指环", "之戒", "戒")),
    ("belt", ("belt", "sash", "腰带", "束带")),
    ("gloves", ("gloves", "gauntlets", "mitts", "wraps", "bracers", "手套", "护手", "手甲", "臂甲", "裹手")),
    ("boots", ("boots", "greaves", "slippers", "shoes", "sandals", "sabatons", "leggings", "长靴", "战靴", "之靴", "拖鞋", "鞋子", "护胫", "靴", "鞋")),
    ("helmet", ("helmet", "helm", "crown", "circlet", "hood", "mask", "hat", "cap", "tiara", "visage", "casque", "头盔", "战盔", "王冠", "头冠", "兜帽", "面具", "之帽", "礼帽", "头饰", "帽")),
    ("body_armour", ("armour", "armor", "plate", "coat", "robe", "vest", "brigandine", "jacket", "raiment", "garb", "regalia", "mail", "cuirass", "tunic", "doublet", "mantle", "护甲", "胸甲", "战铠", "板甲", "法衣", "长袍", "皮甲", "锁甲", "外套", "束衣", "战衣", "铠甲", "之甲")),
    ("relic", ("relic", "urn", "amphora", "vase", "seal relic", "coffer", "tapestry", "incense", "遗物", "圣物", "土罐", "陶罐", "圣杯", "香炉", "挂毯")),
    ("tablet", ("tablet", "石板", "碑牌")),
    ("waystone", ("waystone", "引路石")),
    ("flask", ("flask", "charm", "药剂", "护符")),
    ("jewel", ("jewel", "emerald", "ruby", "sapphire", "diamond", "time-lost", "珠宝", "宝钻", "红玉", "翠绿", "赤红", "钴蓝", "蓝玉")),
]

_TAG_PREFIX_RE = re.compile(r"^(?:\[([^\]]+)\]\s*)?(?:\[([^\]]+)\]\s*)?")
_NUMBER_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_NORM_NUM_RE = re.compile(r"(?<![A-Za-z])[+-]?\d+(?:\.\d+)?%?")
_STRIP_TAGS_RE = re.compile(r"^(?:\[[^\]]+\]\s*)+")

# Map friendly mod kinds to bracket tags emitted by localization.extract_item_mods.
VALID_MOD_KINDS: set[str] = {
    "",
    "prefix",
    "suffix",
    "t1",
    "implicit",
    "fractured",
    "desecrated",
    "enchant",
}


def infer_item_slot(item: dict[str, Any]) -> str:
    """Classify a listing into a PoE2DB slot_id (or ``''`` for currency/gems/other)."""
    rarity = str(item.get("rarity_zh") or "").strip()
    if rarity in {"宝石", "通货"}:
        return ""
    raw_type = str(item.get("raw_type") or "").strip().casefold()
    item_name = str(item.get("item_name") or "").strip().casefold()
    combined = f"{raw_type} {item_name}"
    if not combined.strip():
        return ""
    for slot_id, keywords in _SLOT_MATCH_RULES:
        for kw in keywords:
            if kw in combined:
                return slot_id
    return ""


def item_matches_slot(item: dict[str, Any], slot_filter: str) -> bool:
    """Return True if ``item`` matches a specific slot_id or a parent slot group id."""
    sf = str(slot_filter or "").strip().lower()
    if not sf:
        return True
    item_slot = infer_item_slot(item)
    if not item_slot:
        return False
    if sf == item_slot:
        return True
    children = SLOT_GROUP_TO_CHILDREN.get(sf)
    if children is not None:
        return item_slot in children
    return False


def parse_mod_rules(raw: Any) -> list[dict[str, Any]]:
    """Normalize ``mod_rules`` from JSON string or list into clean rule dicts."""
    parsed = raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
        except Exception:
            # Fallback: plain semicolon/newline separated keywords
            parts = [p.strip() for p in re.split(r"[;\n]+", s) if p.strip()]
            parsed = [{"text": p} for p in parts]
    if not isinstance(parsed, list):
        return []

    rules: list[dict[str, Any]] = []
    for entry in parsed[:10]:
        if isinstance(entry, str):
            text = entry.strip()[:80]
            if text:
                rules.append({"text": text, "min": None, "max": None, "kind": ""})
            continue
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text", "") or "").strip()[:80]
        kind = str(entry.get("kind", "") or "").strip().lower()
        if kind not in VALID_MOD_KINDS:
            kind = ""
        min_val = _parse_opt_num(entry.get("min"))
        max_val = _parse_opt_num(entry.get("max"))
        # Allow kind-only rules (e.g. "only items with T1 mod" or "only fractured") or text rules.
        if not text and not kind:
            continue
        rules.append({"text": text, "min": min_val, "max": max_val, "kind": kind})
    return rules


def parse_mod_exclude(raw: Any) -> list[str]:
    """Normalize comma/newline separated excluded mod keywords."""
    if isinstance(raw, list):
        tokens = [str(x or "").strip() for x in raw]
    else:
        tokens = re.split(r"[,，;\n]+", str(raw or ""))
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        t = tok.strip()[:40]
        if not t:
            continue
        k = t.casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(t)
        if len(out) >= 12:
            break
    return out


def _parse_opt_num(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _extract_mod_tags_and_body(raw_mod: str) -> tuple[list[str], str]:
    text = str(raw_mod or "").strip()
    m = _TAG_PREFIX_RE.match(text)
    tags: list[str] = []
    body = text
    if m:
        if m.group(1):
            tags.append(m.group(1).strip())
        if m.group(2):
            tags.append(m.group(2).strip())
        body = text[m.end() :].strip()
    return tags, body


def _mod_matches_kind(tags: list[str], kind: str) -> bool:
    if not kind:
        return True
    upper_tags = [t.upper() for t in tags]
    joined = " ".join(tags)
    if kind == "prefix":
        return any(re.fullmatch(r"P\d+", t) for t in upper_tags)
    if kind == "suffix":
        return any(re.fullmatch(r"S\d+", t) for t in upper_tags)
    if kind == "t1":
        return any(t in {"P1", "S1"} for t in upper_tags)
    if kind == "implicit":
        return "基底" in joined
    if kind == "fractured":
        return "分裂" in joined
    if kind == "desecrated":
        return "亵渎" in joined
    if kind == "enchant":
        return "附魔" in joined or "涂油" in joined
    return True


def _extract_mod_numbers(body: str) -> list[float]:
    nums: list[float] = []
    for m in _NUMBER_RE.findall(body):
        try:
            nums.append(abs(float(m)))
        except ValueError:
            pass
    return nums


def _single_mod_matches_rule(raw_mod: str, rule: dict[str, Any]) -> bool:
    tags, body = _extract_mod_tags_and_body(raw_mod)
    if not _mod_matches_kind(tags, rule.get("kind", "")):
        return False

    needle = str(rule.get("text", "") or "").strip()
    if needle:
        hay = f"{' '.join(tags)} {body}".casefold()
        # Allow space-separated sub-tokens inside one mod line (e.g. "法术 技能")
        tokens = [tok for tok in needle.casefold().split() if tok]
        if not all(tok in hay for tok in tokens):
            return False

    min_v = rule.get("min")
    max_v = rule.get("max")
    if min_v is not None or max_v is not None:
        nums = _extract_mod_numbers(body)
        if not nums:
            return False
        # For damage ranges like "附加 15 - 36 物理伤害", use max value for min check and min value for max check.
        top_val = max(nums)
        low_val = min(nums)
        if min_v is not None and top_val < min_v:
            return False
        if max_v is not None and low_val > max_v:
            return False

    return True


def evaluate_item_mod_filters(
    item: dict[str, Any],
    *,
    mod_rules: list[dict[str, Any]],
    mod_mode: str = "and",
    mod_exclude: list[str] | None = None,
) -> tuple[bool, list[int]]:
    """Evaluate multi-mod rules & exclusions against an item's mods.

    Returns ``(passed, matched_mod_indices)`` so the UI can highlight matched lines.
    """
    mods = [str(m or "") for m in (item.get("mods") or [])]

    # 1. Exclusion check (also checks corrupted flag if user excludes "已腐化")
    excludes = mod_exclude or []
    if excludes:
        full_hay = " ".join(mods + [str(item.get("item_name") or "")]).casefold()
        if item.get("corrupted"):
            full_hay += " 已腐化 corrupted"
        for ex in excludes:
            if ex.casefold() in full_hay:
                return False, []

    if not mod_rules:
        return True, []

    mode = "or" if str(mod_mode or "and").strip().lower() == "or" else "and"
    matched_indices: set[int] = set()
    rule_hits = 0

    for rule in mod_rules:
        hit_for_rule = False
        for idx, raw_mod in enumerate(mods):
            if _single_mod_matches_rule(raw_mod, rule):
                hit_for_rule = True
                matched_indices.add(idx)
        if hit_for_rule:
            rule_hits += 1
        elif mode == "and":
            return False, []

    if mode == "or" and rule_hits == 0:
        return False, []
    return True, sorted(matched_indices)


def compute_slot_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    """Count items per slot_id and per parent slot group."""
    counts: Counter[str] = Counter()
    for it in items:
        slot = infer_item_slot(it)
        if not slot:
            continue
        counts[slot] += 1
    for grp_id, children in SLOT_GROUP_TO_CHILDREN.items():
        total = sum(counts.get(c, 0) for c in children)
        if total > 0:
            counts[grp_id] = total
    return dict(counts)


def extract_hot_mod_suggestions(items: list[dict[str, Any]], limit: int = 16) -> list[dict[str, Any]]:
    """Extract the most frequent clean mod keywords from a list of items for 1-click filtering."""
    counter: Counter[str] = Counter()
    display_map: dict[str, str] = {}

    for it in items:
        seen_in_item: set[str] = set()
        for raw_mod in (it.get("mods") or []):
            body = _STRIP_TAGS_RE.sub("", str(raw_mod or "")).strip()
            if not body or len(body) > 48:
                continue
            # Build a short searchable phrase (strip numbers/signs, keep core Chinese/English phrase)
            if "技能等级" in body:
                # Keep "+3" etc. out of keyword so user can optionally set min=3, or keep clean stem
                clean = _NORM_NUM_RE.sub("", body).replace("+", "").strip()
            else:
                clean = _NORM_NUM_RE.sub("", body)
            clean = re.sub(r"\s+", " ", clean).strip(" +-:%()（）·-")
            if len(clean) < 2 or len(clean) > 26:
                continue
            key = clean.casefold()
            if key in seen_in_item:
                continue
            seen_in_item.add(key)
            counter[key] += 1
            display_map.setdefault(key, clean)

    return [
        {"text": display_map[k], "count": cnt}
        for k, cnt in counter.most_common(max(1, limit))
    ]
