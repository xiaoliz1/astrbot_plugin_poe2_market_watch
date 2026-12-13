"""Simplified Chinese localization and currency valuation for PoE2 listings."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.localization")

# Official PoE2 currency IDs & English names -> Simplified Chinese.
CURRENCY_ZH_MAP: dict[str, str] = {
    "divine": "神圣石",
    "divineorb": "神圣石",
    "exalted": "崇高石",
    "exaltedorb": "崇高石",
    "greaterexaltedorb": "高阶崇高石",
    "perfectexaltedorb": "完美崇高石",
    "chaos": "混沌石",
    "chaosorb": "混沌石",
    "greaterchaosorb": "高阶混沌石",
    "perfectchaosorb": "完美混沌石",
    "mirror": "卡兰德的魔镜",
    "mirrorofkalandra": "卡兰德的魔镜",
    "mirrorshard": "魔镜碎片",
    "annul": "剥离石",
    "annulment": "剥离石",
    "orbofannulment": "剥离石",
    "annulmentorb": "剥离石",
    "vaal": "瓦尔宝珠",
    "vaalorb": "瓦尔宝珠",
    "regal": "富豪石",
    "regalorb": "富豪石",
    "greaterregalorb": "高阶富豪石",
    "perfectregalorb": "完美富豪石",
    "regalshard": "富豪碎片",
    "alch": "点金石",
    "alchemy": "点金石",
    "orbofalchemy": "点金石",
    "chance": "机会石",
    "orbofchance": "机会石",
    "chanceshard": "机会碎片",
    "transmute": "蜕变石",
    "orboftransmutation": "蜕变石",
    "greaterorboftransmutation": "高阶蜕变石",
    "perfectorboftransmutation": "完美蜕变石",
    "transmutationshard": "蜕变碎片",
    "aug": "增幅石",
    "augmentation": "增幅石",
    "orbofaugmentation": "增幅石",
    "greaterorbofaugmentation": "高阶增幅石",
    "perfectorbofaugmentation": "完美增幅石",
    "artificers": "工匠石",
    "artificersorb": "工匠石",
    "artificersshard": "工匠碎片",
    "fracturingorb": "破裂石",
    "hinekoraslock": "希涅科拉的发丝",
    "cryptickey": "隐秘钥匙",
    "lesserjewellersorb": "低阶宝石匠宝珠",
    "greaterjewellersorb": "高阶宝石匠宝珠",
    "perfectjewellersorb": "完美宝石匠宝珠",
    "gcp": "宝石匠的棱镜",
    "gemcuttersprism": "宝石匠的棱镜",
    "scrap": "护甲片",
    "armourersscrap": "护甲片",
    "whetstone": "磨刀石",
    "blacksmithswhetstone": "磨刀石",
    "etcher": "奥术师蚀刻师",
    "arcanistsetcher": "奥术师蚀刻师",
    "bauble": "玻璃弹珠",
    "glassblowersbauble": "玻璃弹珠",
    "wisdom": "知识卷轴",
    "scrollofwisdom": "知识卷轴",
    "gold": "金币",
}

# Canonical currency identifiers for price math & user threshold parsing.
CURRENCY_CANONICAL_ALIAS: dict[str, str] = {
    "d": "divine",
    "div": "divine",
    "divine": "divine",
    "divineorb": "divine",
    "神圣": "divine",
    "神圣石": "divine",
    "e": "exalted",
    "ex": "exalted",
    "exa": "exalted",
    "exalt": "exalted",
    "exalted": "exalted",
    "exaltedorb": "exalted",
    "崇高": "exalted",
    "崇高石": "exalted",
    "c": "chaos",
    "chaos": "chaos",
    "chaosorb": "chaos",
    "混沌": "chaos",
    "混沌石": "chaos",
    "m": "mirror",
    "mir": "mirror",
    "mirror": "mirror",
    "mirrorofkalandra": "mirror",
    "魔镜": "mirror",
    "镜子": "mirror",
    "卡兰德的魔镜": "mirror",
    "annul": "annul",
    "annulment": "annul",
    "剥离": "annul",
    "剥离石": "annul",
    "vaal": "vaal",
    "瓦尔": "vaal",
    "瓦尔宝珠": "vaal",
    "regal": "regal",
    "富豪": "regal",
    "富豪石": "regal",
    "alch": "alch",
    "点金": "alch",
    "点金石": "alch",
}

# Built-in fallback items (supplemented by bundled item_names_zh.json).
BUILTIN_ITEM_NAMES_ZH: dict[str, str] = {
    "headhunter": "猎首",
    "astramentis": "均衡之符",
    "ingenuity": "独创",
    "temporalis": "时空之物",
    "againstthedarkness": "力抗黑暗",
    "controlledmetamorphosis": "受控变形",
    "fromnothing": "无中生有",
    "prismofbelief": "信仰棱镜",
    "megalomaniac": "妄想症",
    "thelastflame": "最后的烈焰",
    "handofwisdomandaction": "智行之手",
    "pillarsofthecagedgod": "囚神杵",
    "moriorinvictus": "不败亡者",
    "dreamfragments": "梦语之痕",
    "kalandrastouch": "卡兰德之触",
    "ventorsgamble": "赌神芬多",
    "andvarius": "贪婪之拥",
    "mahuxotlsmachination": "玛胡索特尔的阴谋",
    "svalinn": "斯瓦林",
    "olrothsresolve": "奥尔罗斯的决心",
    "meltingmaelstrom": "融解漩涡",
    "riteofpassage": "成人礼",
    "widowhail": "寡妇之雹",
    "polcirkeln": "极圈",
    "thiefstorment": "窃罪",
    "goldrim": "金缕帽",
    "wanderlust": "苦行之履",
    "lifesprig": "生机之记",
    "tabula": "无尽之衣",
    "tabularasa": "无尽之衣",
    "divineorb": "神圣石",
    "exaltedorb": "崇高石",
    "chaosorb": "混沌石",
    "mirrorofkalandra": "卡兰德的魔镜",
    "hinekoraslock": "希涅科拉的发丝",
    "orbofannulment": "剥离石",
    "perfectjewellersorb": "完美宝石匠宝珠",
    "greaterjewellersorb": "高阶宝石匠宝珠",
    "deliriumtablet": "惊悸迷雾石板",
    "breachtablet": "裂隙石板",
    "ritualtablet": "祭祀石板",
    "expeditiontablet": "先祖秘藏石板",
    "irradiatedtablet": "辐射石板",
    "overseertablet": "监工石板",
}

# Common item-name prefixes in PoE2 (e.g. quality / special modifiers on baseType).
ITEM_PREFIX_ZH: tuple[tuple[str, str], ...] = (
    ("exceptional ", "卓越的"),
    ("superior ", "精良的"),
    ("runeforged ", "符文锻造·"),
    ("foulborn ", "污秽·"),
    ("sanctified ", "圣化·"),
    ("corrupted ", "腐化·"),
    ("mirrored ", "镜化·"),
)

RARITY_INFO: dict[str, tuple[str, str]] = {
    "unique": ("🟠", "传奇"),
    "传奇": ("🟠", "传奇"),
    "rare": ("🟡", "稀有"),
    "稀有": ("🟡", "稀有"),
    "magic": ("🔵", "魔法"),
    "魔法": ("🔵", "魔法"),
    "normal": ("⚪", "普通"),
    "普通": ("⚪", "普通"),
    "currency": ("💰", "通货"),
    "通货": ("💰", "通货"),
    "gem": ("💎", "宝石"),
    "宝石": ("💎", "宝石"),
    "divination card": ("🃏", "命运卡"),
    "命运卡": ("🃏", "命运卡"),
    "quest": ("🟢", "任务"),
    "任务": ("🟢", "任务"),
}

FRAME_TYPE_TO_RARITY: dict[int, str] = {
    0: "normal",
    1: "magic",
    2: "rare",
    3: "unique",
    4: "gem",
    5: "currency",
    6: "divination card",
    7: "quest",
    9: "unique",  # relic / foil unique
}

METHOD_ZH_MAP: dict[str, str] = {
    "psapi": "市集直购",
    "merchant": "市集直购",
    "stash": "仓库上架",
    "forum": "论坛上架",
}

_BRACKET_PIPE_RE = re.compile(r"\[[^|\]]+\|([^\]]+)\]")
_BRACKET_SIMPLE_RE = re.compile(r"\[([^\]]+)\]")
_PRICE_INPUT_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z\u4e00-\u9fff]+)?\s*$"
)
_MOD_NUMBER_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_WAYSTONE_RE = re.compile(r"^Waystone\s*\(Tier\s*(\d+)\)$", re.IGNORECASE)
_UNCUT_GEM_RE = re.compile(
    r"^Uncut\s+(Skill|Support|Spirit)\s+Gem\s*\(Level\s*(\d+)\)$", re.IGNORECASE
)
_UNCUT_GEM_ZH = {"skill": "技能", "support": "辅助", "spirit": "精魂"}


def normalize_key(text: str) -> str:
    """Normalize an English/Chinese name into an alphanumeric lowercase key."""
    return "".join(ch.casefold() for ch in str(text or "") if ch.isalnum())


def load_item_dict(path: Path | None = None) -> dict[str, str]:
    """Load bundled ``item_names_zh.json`` merged with built-in fallbacks."""
    merged = dict(BUILTIN_ITEM_NAMES_ZH)
    target = path or Path(__file__).with_name("item_names_zh.json")
    if not target.exists():
        return merged
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        LOGGER.warning("读取简体物品词表失败：%s", target)
        return merged
    rows = (
        payload.get("items")
        if isinstance(payload, dict) and isinstance(payload.get("items"), dict)
        else payload
    )
    if isinstance(rows, dict):
        for key, value in rows.items():
            if key and isinstance(value, str) and value.strip():
                merged[normalize_key(str(key))] = value.strip()
    return merged


def load_stat_templates(path: Path | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """Load bundled ``stat_names_zh.json`` into ``(by_full_id, by_hash_suffix)``."""
    by_id: dict[str, str] = {}
    by_hash: dict[str, str] = {}
    target = path or Path(__file__).with_name("stat_names_zh.json")
    if not target.exists():
        return by_id, by_hash
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        LOGGER.warning("读取简体词缀模板表失败：%s", target)
        return by_id, by_hash
    rows = (
        payload.get("stats")
        if isinstance(payload, dict) and isinstance(payload.get("stats"), dict)
        else payload
    )
    if isinstance(rows, dict):
        for sid, text in rows.items():
            if sid and isinstance(text, str) and text.strip():
                clean_id = str(sid).strip()
                clean_text = text.strip()
                by_id[clean_id] = clean_text
                if "." in clean_id:
                    by_hash.setdefault(clean_id.split(".", 1)[1], clean_text)
    return by_id, by_hash


ITEM_NAMES_ZH: dict[str, str] = load_item_dict()
STAT_TEMPLATES_BY_ID, STAT_TEMPLATES_BY_HASH = load_stat_templates()


def update_stat_templates(new_stats: dict[str, str]) -> int:
    """Merge freshly fetched official Simplified Chinese stat templates into memory."""
    added = 0
    for sid, text in new_stats.items():
        if not sid or not isinstance(text, str) or not text.strip():
            continue
        clean_id = str(sid).strip()
        clean_text = text.strip()
        if STAT_TEMPLATES_BY_ID.get(clean_id) != clean_text:
            STAT_TEMPLATES_BY_ID[clean_id] = clean_text
            added += 1
        if "." in clean_id:
            suffix = clean_id.split(".", 1)[1]
            STAT_TEMPLATES_BY_HASH.setdefault(suffix, clean_text)
    return added


def _lookup_item_zh(
    raw: str, lookup: dict[str, str], *, allow_suffix_match: bool = True
) -> str:
    """Look up an English item/base name in Simplified Chinese, handling common prefixes."""
    text = str(raw or "").strip()
    if not text:
        return ""
    m_way = _WAYSTONE_RE.match(text)
    if m_way:
        return f"引路石 (T{m_way.group(1)})"
    m_gem = _UNCUT_GEM_RE.match(text)
    if m_gem:
        kind = _UNCUT_GEM_ZH.get(m_gem.group(1).casefold(), m_gem.group(1))
        return f"未切割{kind}宝石 (Lv.{m_gem.group(2)})"

    key = normalize_key(text)
    direct = lookup.get(key) or CURRENCY_ZH_MAP.get(key)
    if direct:
        return direct

    lower = text.casefold()
    for eng_prefix, zh_prefix in ITEM_PREFIX_ZH:
        if lower.startswith(eng_prefix):
            rest = text[len(eng_prefix) :].strip()
            rest_zh = lookup.get(normalize_key(rest))
            if rest_zh:
                return f"{zh_prefix}{rest_zh}"

    if allow_suffix_match:
        # Fallback for multi-word bases with an unrecognized modifier prefix (e.g. "Runeforged Secured Wraps").
        words = text.split()
        for start in range(1, len(words)):
            candidate = " ".join(words[start:])
            found = lookup.get(normalize_key(candidate))
            if found:
                return found
    return ""


def currency_name_zh(currency: str) -> str:
    """Translate a PoE2 currency ID/name to Simplified Chinese, keeping raw fallback."""
    raw = str(currency or "").strip()
    if not raw:
        return "未知通货"
    key = normalize_key(raw)
    return CURRENCY_ZH_MAP.get(key, raw)


def canonical_currency(currency: str) -> str:
    """Map a currency ID or user alias (e.g., ``d`` / ``神圣石``) to canonical key."""
    raw = str(currency or "").strip()
    if not raw:
        return ""
    key = normalize_key(raw)
    return CURRENCY_CANONICAL_ALIAS.get(key, key)


def rarity_badge(item: dict[str, Any]) -> tuple[str, str]:
    """Return ``(emoji, zh_label)`` for a fetched PoE2 item."""
    rarity_raw = str(item.get("rarity", "") or "").strip().casefold()
    if rarity_raw in RARITY_INFO:
        return RARITY_INFO[rarity_raw]
    frame_type = item.get("frameType")
    if isinstance(frame_type, int) and frame_type in FRAME_TYPE_TO_RARITY:
        return RARITY_INFO[FRAME_TYPE_TO_RARITY[frame_type]]
    return ("📦", rarity_raw.title() if rarity_raw else "物品")


def listing_method_zh(method: str | None) -> str:
    """Translate PoE2 listing method to concise Simplified Chinese."""
    raw = str(method or "").strip().casefold()
    if not raw:
        return "市集上架"
    return METHOD_ZH_MAP.get(raw, raw)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def localize_item_display_name(
    item: dict[str, Any], custom_dict: dict[str, str] | None = None
) -> str:
    """Render a clean Simplified Chinese item name (supports both EN and native CN payloads)."""
    lookup = custom_dict if custom_dict is not None else ITEM_NAMES_ZH
    name = str(item.get("name", "") or "").strip()
    type_line = str(item.get("typeLine", "") or "").strip()
    base_type = str(item.get("baseType", "") or "").strip()

    # Native CN payloads already carry Simplified Chinese names/baseTypes.
    if _has_cjk(name) or _has_cjk(base_type) or _has_cjk(type_line):
        clean_base = base_type or type_line
        if name and clean_base and name != clean_base:
            rarity = str(item.get("rarity", "") or "").strip().casefold()
            frame_type = item.get("frameType")
            is_unique = rarity in {"unique", "传奇"} or frame_type in {3, 9}
            if is_unique:
                return f"{name} · {clean_base}"
            return clean_base
        return name or clean_base or "未知物品"

    # 1. Unique / named items (both name and base/typeLine present).
    if name:
        combined_zh = _lookup_item_zh(
            f"{name} {base_type or type_line}", lookup, allow_suffix_match=False
        )
        if combined_zh:
            return combined_zh
        name_zh = _lookup_item_zh(name, lookup, allow_suffix_match=False)
        base_zh = _lookup_item_zh(base_type, lookup) or _lookup_item_zh(type_line, lookup)
        if name_zh and base_zh and name_zh != base_zh:
            return f"{name_zh} · {base_zh}"
        if name_zh:
            return name_zh
        if base_zh:
            # Rare items have randomly generated English names; show the Simplified Chinese base!
            return base_zh
        return f"{name} {type_line}".strip()

    # 2. Magic / Normal / Currency / Gem / Tablet items (name is empty).
    # Prefer baseType first because magic typeLine includes English affix names!
    base_zh = _lookup_item_zh(base_type, lookup) or _lookup_item_zh(type_line, lookup)
    if base_zh:
        return base_zh
    return base_type or type_line or "未知物品"


def clean_poe2_mod_text(text: str) -> str:
    """Strip PoE2 rich-text link brackets such as ``[Resistances|Cold Resistance]``."""
    cleaned = _BRACKET_PIPE_RE.sub(r"\1", str(text or ""))
    cleaned = _BRACKET_SIMPLE_RE.sub(r"\1", cleaned)
    return " ".join(cleaned.split())


def _fill_zh_stat_template(template: str, english_desc: str) -> str | None:
    """Fill numeric ``#`` placeholders in an official Simplified Chinese stat template."""
    tpl = template.strip()
    if not tpl:
        return None
    placeholder_count = tpl.count("#")
    if placeholder_count == 0:
        return tpl

    numbers = _MOD_NUMBER_RE.findall(english_desc)
    if len(numbers) != placeholder_count:
        return None

    low_en = english_desc.casefold()
    # Handle negative polarity wording when GGG uses an "increased" stat ID for "reduced".
    if ("reduced" in low_en or "less " in low_en) and "降低" not in tpl and "减少" not in tpl:
        if "提高" in tpl:
            tpl = tpl.replace("提高", "降低")
        elif "增加" in tpl:
            tpl = tpl.replace("增加", "减少")

    out = tpl
    for num in numbers:
        idx = out.find("#")
        if idx < 0:
            break
        # Avoid producing "++40" when the template already has "+#".
        val = num
        if idx > 0 and out[idx - 1] == "+" and val.startswith("+"):
            val = val[1:]
        elif idx > 0 and out[idx - 1] == "-" and val.startswith("-"):
            val = val[1:]
        out = out[:idx] + val + out[idx + 1 :]

    if "#" in out:
        return None
    return " ".join(out.split())


def translate_mod_entry(
    entry: dict[str, Any] | str,
    *,
    by_id: dict[str, str] | None = None,
    by_hash: dict[str, str] | None = None,
) -> str:
    """Translate a PoE2 mod entry to Simplified Chinese via its official stat hash."""
    if isinstance(entry, str):
        return clean_poe2_mod_text(entry)

    raw_desc = str(entry.get("description") or entry.get("text") or "")
    cleaned_en = clean_poe2_mod_text(raw_desc)
    # Tencent CN API already returns native Simplified Chinese mod text.
    if _has_cjk(cleaned_en):
        return cleaned_en
    raw_hash = str(entry.get("hash") or "").strip()
    if not raw_hash:
        return cleaned_en

    stat_id = raw_hash[5:] if raw_hash.startswith("stat.") else raw_hash
    id_map = by_id if by_id is not None else STAT_TEMPLATES_BY_ID
    hash_map = by_hash if by_hash is not None else STAT_TEMPLATES_BY_HASH

    template = id_map.get(stat_id)
    if not template and "." in stat_id:
        suffix = stat_id.split(".", 1)[1]
        domain = str(entry.get("domain") or "").strip()
        if domain:
            template = id_map.get(f"{domain}.{suffix}")
        if not template:
            template = hash_map.get(suffix)

    if template:
        rendered = _fill_zh_stat_template(template, cleaned_en)
        if rendered:
            return rendered

    return cleaned_en


def extract_item_mods(item: dict[str, Any], max_mods: int = 24) -> list[str]:
    """Extract Simplified Chinese mod lines from a fetched PoE2 item (explicit/desecrated before runes)."""
    if max_mods <= 0:
        return []

    ordered_fields = (
        ("enchantMods", "附魔"),
        ("implicitMods", "基底"),
        ("fracturedMods", "破裂"),
        ("explicitMods", ""),
        ("desecratedMods", "亵渎"),
        ("craftedMods", "工艺"),
        ("runeMods", "符文"),
    )
    results: list[str] = []
    seen_texts: set[str] = set()

    for field_name, prefix in ordered_fields:
        entries = item.get(field_name)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if len(results) >= max_mods:
                return results
            tier_tag = ""
            extra_prefix = prefix
            if isinstance(entry, dict):
                flags = entry.get("flags")
                if isinstance(flags, dict) and flags.get("desecrated") and not extra_prefix:
                    extra_prefix = "亵渎"
                elif isinstance(flags, dict) and flags.get("fractured") and not extra_prefix:
                    extra_prefix = "破裂"
                mods_meta = entry.get("mods")
                if isinstance(mods_meta, list):
                    tiers = [
                        str(m.get("tier")).strip()
                        for m in mods_meta
                        if isinstance(m, dict) and m.get("tier")
                    ]
                    if tiers:
                        tier_tag = f"[{'/'.join(tiers[:2])}] "
                desc = translate_mod_entry(entry)
            elif isinstance(entry, str):
                desc = translate_mod_entry(entry)
            else:
                continue

            if not desc or desc in seen_texts:
                continue
            seen_texts.add(desc)
            tag = f"[{extra_prefix}] " if extra_prefix else ""
            results.append(f"{tag}{tier_tag}{desc}")

    return results


@dataclass
class ExchangeRates:
    """Current league currency exchange rates (from Poe2Scout)."""

    divine_in_exalted: float = 0.0  # e.g., 1 Divine = 480 Exalted
    divine_in_chaos: float = 0.0  # e.g., 1 Divine = 12.5 Chaos
    mirror_in_divine: float = 500.0  # fallback estimate when mirror rate absent

    def to_divine(self, amount: float | None, currency: str) -> float | None:
        """Convert a listing price into Divine Orb equivalent, or None if unknown."""
        if amount is None or amount < 0:
            return None
        canon = canonical_currency(currency)
        if canon == "divine":
            return float(amount)
        if canon == "mirror":
            return float(amount) * self.mirror_in_divine
        if canon == "exalted":
            if self.divine_in_exalted > 0:
                return float(amount) / self.divine_in_exalted
            return None
        if canon == "chaos":
            if self.divine_in_chaos > 0:
                return float(amount) / self.divine_in_chaos
            return None
        return None

    def to_exalted(self, amount: float | None, currency: str) -> float | None:
        """Convert a listing price into Exalted Orb equivalent, or None if unknown."""
        if amount is None or amount < 0:
            return None
        canon = canonical_currency(currency)
        if canon == "exalted":
            return float(amount)
        div_val = self.to_divine(amount, currency)
        if div_val is not None and self.divine_in_exalted > 0:
            return div_val * self.divine_in_exalted
        return None


def format_decimal_amount(value: Any) -> str:
    """Format a price amount without trailing ``.0`` noise."""
    if value is None:
        return ""
    try:
        dec = Decimal(str(value))
        if not dec.is_finite():
            return str(value)
        text = format(dec.normalize(), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    except (InvalidOperation, ValueError):
        return str(value)


def parse_price_threshold(text: str) -> tuple[float, str] | None:
    """Parse user threshold text such as ``1d``, ``0.5神圣``, ``50e``, ``20c``, ``0``.

    Returns ``(amount, canonical_currency)`` where currency is ``"divine"``,
    ``"exalted"``, or ``"chaos"`` (defaults to ``"divine"`` when omitted).
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw in {"0", "0d", "0e", "0c", "无", "不限", "关闭", "off", "none"}:
        return (0.0, "divine")
    match = _PRICE_INPUT_RE.match(raw)
    if not match:
        return None
    try:
        amount = float(match.group(1))
    except ValueError:
        return None
    if amount < 0:
        return None
    unit_raw = match.group(2) or "divine"
    canon = canonical_currency(unit_raw)
    if canon not in {"divine", "exalted", "chaos"}:
        return None
    return (amount, canon)


def format_threshold_zh(amount: float, currency: str = "divine") -> str:
    """Format a price threshold in Simplified Chinese."""
    if amount <= 0:
        return "不限（推送全部上架）"
    return f"≥ {format_decimal_amount(amount)} {currency_name_zh(currency)}"
