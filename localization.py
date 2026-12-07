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
    "lesserjewellersorb": "低阶工匠宝石匠宝珠",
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

# Common popular PoE2 uniques / high-value items (extendable via item_names_zh.json).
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
    "distilledisolation": "精炼孤立",
    "distilledsuffering": "精炼苦痛",
    "distilledfear": "精炼恐惧",
    "distilleddespair": "精炼绝望",
    "omenofwhittling": "削切预兆",
    "omenofsinistralannulment": "左旋剥离预兆",
    "omenofdextralannulment": "右旋剥离预兆",
    "omenofsinistralerasure": "左旋抹除预兆",
    "omenofdextralerasure": "右旋抹除预兆",
    "omenofamelioration": "改善预兆",
    "deliriumtablet": "惊悸碑牌",
    "breachtablet": "裂隙碑牌",
    "ritualtablet": "祭祀碑牌",
    "expeditiontablet": "先祖秘藏碑牌",
    "irradiatedtablet": "辐射碑牌",
    "overseertablet": "监工碑牌",
}

RARITY_INFO: dict[str, tuple[str, str]] = {
    "unique": ("🟠", "传奇"),
    "rare": ("🟡", "稀有"),
    "magic": ("🔵", "魔法"),
    "normal": ("⚪", "普通"),
    "currency": ("💰", "通货"),
    "gem": ("💎", "宝石"),
    "divination card": ("🃏", "命运卡"),
    "quest": ("🟢", "任务"),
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


def normalize_key(text: str) -> str:
    """Normalize an English/Chinese name into an alphanumeric lowercase key."""
    return "".join(ch.casefold() for ch in str(text or "") if ch.isalnum())


def load_optional_item_dict(path: Path | None = None) -> dict[str, str]:
    """Load optional ``item_names_zh.json`` dictionary if present beside the plugin."""
    merged = dict(BUILTIN_ITEM_NAMES_ZH)
    target = path or Path(__file__).with_name("item_names_zh.json")
    if not target.exists():
        return merged
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        LOGGER.warning("读取可选物品词表失败：%s", target)
        return merged
    rows = payload.get("items") if isinstance(payload, dict) and isinstance(payload.get("items"), dict) else payload
    if isinstance(rows, dict):
        for key, value in rows.items():
            if key and isinstance(value, str) and value.strip():
                merged[normalize_key(str(key))] = value.strip()
    return merged


ITEM_NAMES_ZH: dict[str, str] = load_optional_item_dict()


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


def localize_item_display_name(
    item: dict[str, Any], custom_dict: dict[str, str] | None = None
) -> str:
    """Build a readable Simplified Chinese item name, always preserving unknown originals."""
    lookup = custom_dict if custom_dict is not None else ITEM_NAMES_ZH
    name = str(item.get("name", "") or "").strip()
    type_line = str(item.get("typeLine", "") or "").strip()
    base_type = str(item.get("baseType", "") or "").strip()

    # Exact unique / combined lookup first.
    if name and type_line:
        combined_zh = lookup.get(normalize_key(f"{name}{type_line}"))
        if combined_zh:
            return f"{combined_zh} ({name} {type_line})"
        name_zh = lookup.get(normalize_key(name))
        base_zh = lookup.get(normalize_key(type_line)) or lookup.get(
            normalize_key(base_type)
        )
        if name_zh and base_zh and name_zh != base_zh:
            return f"{name_zh} · {base_zh} ({name})"
        if name_zh:
            return f"{name_zh} ({name} {type_line})"
        if base_zh:
            return f"{name} · {base_zh} ({type_line})"
        return f"{name} {type_line}"

    primary = name or type_line or base_type
    if not primary:
        return "未知物品"
    zh = lookup.get(normalize_key(primary)) or CURRENCY_ZH_MAP.get(normalize_key(primary))
    if zh and zh.casefold() != primary.casefold():
        return f"{zh} ({primary})"
    return primary


def clean_poe2_mod_text(text: str) -> str:
    """Strip PoE2 rich-text link brackets such as ``[Resistances|Cold Resistance]``."""
    cleaned = _BRACKET_PIPE_RE.sub(r"\1", str(text or ""))
    cleaned = _BRACKET_SIMPLE_RE.sub(r"\1", cleaned)
    return " ".join(cleaned.split())


def extract_item_mods(item: dict[str, Any], max_mods: int = 4) -> list[str]:
    """Extract concise mod lines from a PoE2 item, supporting both str and dict entries."""
    if max_mods <= 0:
        return []

    ordered_fields = (
        ("enchantMods", "附魔"),
        ("fracturedMods", "破裂"),
        ("runeMods", "符文"),
        ("implicitMods", "基底"),
        ("explicitMods", ""),
        ("desecratedMods", "亵渎"),
        ("craftedMods", "工艺"),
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
            if isinstance(entry, str):
                raw_desc = entry
            elif isinstance(entry, dict):
                raw_desc = str(entry.get("description") or entry.get("text") or "")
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
            else:
                continue

            desc = clean_poe2_mod_text(raw_desc)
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
