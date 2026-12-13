"""Live market analytics: aggregate active & sold listings into crafting selection insights."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from .localization import ExchangeRates, canonical_currency
from .models import WatchTarget, format_duration_zh
from .streamer_profiles import build_poeninja_profile_url, lookup_streamer_profile

# Order matters: more specific terms before generic terms.
_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("箭袋", ("quiver", "箭袋")),
    ("弓", ("bow", "长弓", "短弓", "之弓", "弓")),
    ("弩", ("crossbow", "十字弓", "战弩", "重弩", "弩")),
    ("法杖", ("wand", "法杖", "魔杖")),
    ("权杖", ("sceptre", "权杖")),
    ("长杖/战杖", ("quarterstaff", "staff", "长杖", "战杖", "法棍")),
    ("法器/聚能器", ("focus", "聚能", "法器", "法球")),
    ("盾牌", ("shield", "buckler", "塔盾", "圆盾", "巴盾", "盾")),
    ("长矛/长枪", ("spear", "长矛", "飞矛", "长枪", "战矛")),
    ("匕首/爪", ("dagger", "claw", "匕首", "利爪")),
    ("近战武器", ("mace", "sword", "axe", "flail", "hammer", "锤", "战斧", "长剑", "巨剑", "重锤", "战锤", "链锤", "斧")),
    ("胸甲", ("armour", "armor", "plate", "coat", "robe", "vest", "brigandine", "jacket", "raiment", "garb", "regalia", "mail", "胸甲", "战铠", "板甲", "法衣", "长袍", "皮甲", "锁甲", "外套")),
    ("头盔", ("helmet", "helm", "crown", "circlet", "hood", "mask", "hat", "cap", "tiara", "visage", "头盔", "战盔", "王冠", "头冠", "兜帽", "面具", "之帽", "礼帽")),
    ("鞋子", ("boots", "greaves", "slippers", "shoes", "sandals", "sabatons", "长靴", "战靴", "之靴", "拖鞋", "鞋子", "鞋")),
    ("手套", ("gloves", "gauntlets", "mitts", "wraps", "bracers", "手套", "护手", "臂甲", "手甲", "裹手")),
    ("戒指", ("ring", "戒指", "指环", "之戒", "戒")),
    ("护身符", ("amulet", "talisman", "护身符", "项链", "魔符", "坠饰")),
    ("腰带", ("belt", "sash", "腰带", "束带")),
    ("珠宝", ("jewel", "emerald", "ruby", "sapphire", "diamond", "time-lost", "珠宝", "宝钻", "翠绿", "赤红", "钴蓝")),
    ("药剂/护符", ("flask", "charm", "药剂", "护符")),
    ("碑牌/引路石", ("waystone", "tablet", "引路石", "碑牌", "石板")),
]

_NUM_RE = re.compile(r"(?<![A-Za-z])[+-]?\d+(?:\.\d+)?%?")
_TAG_PREFIX_RE = re.compile(r"^(?:\[[^\]]+\]\s*)+")


def infer_item_category(item: dict[str, Any]) -> str:
    """Classify a normalized listing into a concise Chinese equipment category."""
    rarity = str(item.get("rarity_zh") or "").strip()
    if rarity == "宝石":
        return "技能宝石"
    if rarity == "通货":
        return "通货材料"

    raw_type = str(item.get("raw_type") or "").strip().casefold()
    item_name = str(item.get("item_name") or "").strip().casefold()
    combined = f"{raw_type} {item_name}"

    for label, keywords in _CATEGORY_RULES:
        for kw in keywords:
            if kw in combined:
                return label
    return "其他装备"


def extract_item_base_label(item: dict[str, Any]) -> tuple[str, str]:
    """Return ``(canonical_key, display_label)`` for grouping identical bases."""
    item_name = str(item.get("item_name") or "").strip()
    raw_type = str(item.get("raw_type") or "").strip()
    rarity = str(item.get("rarity_zh") or "").strip()

    # For Unique items displayed as "传奇名 · 底材名", keep full name so distinct uniques don't collide.
    if rarity == "传奇" and item_name:
        key = (raw_type or item_name).casefold()
        if "·" in item_name:
            key = item_name.casefold()
        return key, item_name

    # For craftable Rare / Magic / Normal gear, item_name is already the localized base name.
    display = item_name or raw_type or "未知底材"
    if raw_type and raw_type.casefold() not in display.casefold():
        display = f"{display} ({raw_type})"
    key = (raw_type or item_name or "unknown").casefold()
    return key, display


def normalize_mod_template(raw_mod: str) -> str:
    """Normalize a mod line into a clean template (preserve Desecrated/Implicit tag, mask roll numbers)."""
    text = str(raw_mod or "").strip()
    if not text:
        return ""
    is_desecrated = "[亵渎]" in text
    is_implicit = "[基底]" in text
    body = _TAG_PREFIX_RE.sub("", text).strip()
    if not body:
        return ""
    # Preserve skill level numbers like "+3" / "+4" / "+5" since tier matters hugely; mask other numbers.
    if "技能等级" in body or "all spell" in body.casefold() or "level of all" in body.casefold():
        tmpl = body
    else:
        tmpl = _NUM_RE.sub("#", body)
    tmpl = " ".join(tmpl.split())
    if is_desecrated:
        return f"[亵渎] {tmpl}"
    if is_implicit:
        return f"[基底] {tmpl}"
    return tmpl


def _listing_divine(item: dict[str, Any], rates: ExchangeRates | None) -> float | None:
    raw_div = item.get("divine_value")
    if isinstance(raw_div, (int, float)):
        val = float(raw_div)
        return val if val < 999999 else None
    amt = item.get("price_amount")
    cur = str(item.get("price_currency") or "")
    if amt is None or not cur:
        return None
    try:
        famt = float(amt)
    except (TypeError, ValueError):
        return None
    ccur = canonical_currency(cur)
    if ccur == "divine":
        return famt
    if rates is not None:
        conv = rates.to_divine(famt, cur)
        if conv is not None:
            return float(conv)
    return None


def listing_meets_divine_threshold(
    item: dict[str, Any], min_divine: float, rates: ExchangeRates | None
) -> bool:
    """Return True if a listing is priced >= ``min_divine`` Divine (including Mirror listings)."""
    if min_divine <= 0:
        return True
    cur = canonical_currency(str(item.get("price_currency") or ""))
    amt = item.get("price_amount")
    if cur == "mirror":
        try:
            return float(amt or 0) > 0
        except (TypeError, ValueError):
            return False
    div_val = _listing_divine(item, rates)
    if div_val is not None:
        return div_val >= min_divine
    return False


def build_seller_volume_ranking(
    targets: list[WatchTarget],
    *,
    rates: ExchangeRates | None = None,
    group: str = "",
    price_threshold_divine: float = 1.0,
    craftable_only: bool = False,
) -> list[dict[str, Any]]:
    """Build per-streamer ranking of total listed, >=ND high-value listed, and sold counts."""
    group_filter = str(group or "").strip().casefold()
    thresh = max(0.0, float(price_threshold_divine or 1.0))
    rows: list[dict[str, Any]] = []

    for target in targets:
        if group_filter and target.group.casefold() != group_filter:
            continue

        active_all = [x for x in target.recent_listings if isinstance(x, dict)]
        sold_all = [
            x
            for x in target.sold_listings
            if isinstance(x, dict) and x.get("sale_status") == "sold"
        ]
        if craftable_only:
            active_items = [
                x for x in active_all if str(x.get("rarity_zh") or "") not in {"传奇", "通货", "宝石"}
            ]
            sold_items = [
                x for x in sold_all if str(x.get("rarity_zh") or "") not in {"传奇", "通货", "宝石"}
            ]
        else:
            active_items = active_all
            sold_items = sold_all

        listed_high = 0
        listed_ge_1d = 0
        listed_ge_5d = 0
        listed_divs: list[float] = []
        cats: Counter[str] = Counter()
        bases: Counter[str] = Counter()

        for it in active_items:
            if listing_meets_divine_threshold(it, thresh, rates):
                listed_high += 1
            if listing_meets_divine_threshold(it, 1.0, rates):
                listed_ge_1d += 1
            if listing_meets_divine_threshold(it, 5.0, rates):
                listed_ge_5d += 1
            dv = _listing_divine(it, rates)
            if dv is not None:
                listed_divs.append(dv)
            cats[infer_item_category(it)] += 1
            _, bl = extract_item_base_label(it)
            bases[bl] += 1

        sold_high = 0
        sold_ge_1d = 0
        fast_sold = 0
        sold_divs: list[float] = []
        for it in sold_items:
            if listing_meets_divine_threshold(it, thresh, rates):
                sold_high += 1
            if listing_meets_divine_threshold(it, 1.0, rates):
                sold_ge_1d += 1
            dur = it.get("duration_seconds")
            if isinstance(dur, int) and dur <= 7200:
                fast_sold += 1
            dv = _listing_divine(it, rates)
            if dv is not None:
                sold_divs.append(dv)
            cats[infer_item_category(it)] += 1
            _, bl = extract_item_base_label(it)
            bases[bl] += 1

        cached_listed = len(active_items)
        market_total = (
            max(int(target.market_total or 0), len(active_all))
            if not craftable_only
            else cached_listed
        )
        high_pct = round((listed_high / cached_listed) * 100.0, 1) if cached_listed > 0 else 0.0
        default_twitch, default_specialty = lookup_streamer_profile(
            target.account, target.alias
        )
        rows.append(
            {
                "key": target.key,
                "account": target.account,
                "alias": target.alias or target.account,
                "display_name": target.display_name,
                "group": target.group,
                "enabled": bool(target.enabled),
                "twitch_url": target.twitch_url or default_twitch,
                "ninja_url": build_poeninja_profile_url(target.account),
                "specialty": target.specialty or default_specialty,
                "market_total": market_total,
                "cached_listed": cached_listed,
                "listed_high_count": listed_high,
                "listed_high_pct": high_pct,
                "listed_ge_1d": listed_ge_1d,
                "listed_ge_5d": listed_ge_5d,
                "sold_cached": len(sold_items),
                "sold_total": int(target.total_sold or 0) if not craftable_only else len(sold_items),
                "sold_high_count": sold_high,
                "sold_ge_1d": sold_ge_1d,
                "fast_sold_count": fast_sold,
                "avg_listed_divine": round(sum(listed_divs) / len(listed_divs), 2)
                if listed_divs
                else None,
                "max_listed_divine": round(max(listed_divs), 2) if listed_divs else None,
                "avg_sold_divine": round(sum(sold_divs) / len(sold_divs), 2)
                if sold_divs
                else None,
                "top_cats": [k for k, _ in cats.most_common(3)],
                "top_bases": [k for k, _ in bases.most_common(2)],
            }
        )

    rows.sort(
        key=lambda x: (
            x["listed_high_count"],
            x["sold_high_count"],
            x["market_total"],
            x["cached_listed"],
        ),
        reverse=True,
    )
    return rows


def format_seller_ranking_text(
    rows: list[dict[str, Any]],
    *,
    threshold_div: float = 1.0,
    league: str = "",
    limit: int = 20,
) -> str:
    """Format per-streamer listed count & >=ND high-value count for QQ / clipboard."""
    t_lbl = f"{threshold_div:g}D"
    active_rows = [
        r for r in rows if r.get("market_total", 0) > 0 or r.get("sold_total", 0) > 0
    ]
    total_high = sum(int(r.get("listed_high_count", 0)) for r in active_rows)
    total_cached = sum(int(r.get("cached_listed", 0)) for r in active_rows)
    total_mkt = sum(int(r.get("market_total", 0)) for r in active_rows)

    lines = [
        f"💎 PoE2 主播上架与 ≥{t_lbl} 高价货排行{f'（{league}）' if league else ''}",
        f"有货主播 {len(active_rows)}/{len(rows)} 人｜市集总在售 {total_mkt} 件｜缓存 {total_cached} 件中 ≥{t_lbl} 共 {total_high} 件",
    ]
    if not active_rows:
        lines.append("当前暂无在售或成交数据。")
        return "\n".join(lines)

    for idx, r in enumerate(active_rows[:limit], 1):
        mkt = r["market_total"]
        cached = r["cached_listed"]
        mkt_part = f"总挂{mkt}(缓存{cached})" if mkt > cached else f"挂{cached}"
        hi = r["listed_high_count"]
        pct = f"{r['listed_high_pct']}%" if cached > 0 else "0%"
        max_p = f"｜最高{r['max_listed_divine']}D" if r.get("max_listed_divine") else ""
        sold_p = (
            f"｜已售{r['sold_total']}(≥{t_lbl}:{r['sold_high_count']})"
            if r.get("sold_total", 0) > 0
            else ""
        )
        lines.append(
            f"{idx}. {r['alias']} [{r['group']}]：{mkt_part}｜≥{t_lbl}: {hi}件({pct}){max_p}{sold_p}"
        )
    return "\n".join(lines)


def build_market_analytics(
    targets: list[WatchTarget],
    *,
    rates: ExchangeRates | None = None,
    group: str = "",
    craftable_only: bool = True,
    min_divine: float = 0.0,
    price_threshold_divine: float = 1.0,
    top_n: int = 20,
) -> dict[str, Any]:
    """Aggregate all monitored targets' active & sold listings into actionable crafting stats."""
    group_filter = str(group or "").strip().casefold()
    min_div = max(0.0, float(min_divine or 0.0))
    limit_n = max(5, min(50, int(top_n or 20)))

    total_listed = 0
    total_sold = 0
    total_fast_sold = 0
    total_high_conf = 0
    all_sold_durations: list[int] = []

    def _new_bucket(label: str, category: str = "") -> dict[str, Any]:
        return {
            "label": label,
            "category": category or label,
            "listed_count": 0,
            "sold_count": 0,
            "fast_sold_count": 0,
            "high_conf_count": 0,
            "listed_divs": [],
            "sold_divs": [],
            "durations": [],
            "ilvls": [],
            "sellers": Counter(),
            "sold_mods": Counter(),
            "listed_mods": Counter(),
            "samples": [],
        }

    cat_buckets: dict[str, dict[str, Any]] = {}
    base_buckets: dict[str, dict[str, Any]] = {}
    crafter_buckets: dict[str, dict[str, Any]] = {}
    global_sold_mods: Counter[str] = Counter()
    global_fast_mods: Counter[str] = Counter()
    global_listed_mods: Counter[str] = Counter()

    def _passes_item_filter(item: dict[str, Any], div_val: float | None) -> bool:
        rarity = str(item.get("rarity_zh") or "").strip()
        if craftable_only and rarity in {"传奇", "通货", "宝石"}:
            return False
        if min_div > 0 and not listing_meets_divine_threshold(item, min_div, rates):
            return False
        return True

    for target in targets:
        if group_filter and target.group.casefold() != group_filter:
            continue
        seller_label = target.alias or target.account

        # 1. Active listings
        for item in target.recent_listings:
            if not isinstance(item, dict):
                continue
            div_val = _listing_divine(item, rates)
            if not _passes_item_filter(item, div_val):
                continue
            total_listed += 1
            cat = infer_item_category(item)
            b_key, b_label = extract_item_base_label(item)

            cb = cat_buckets.setdefault(cat, _new_bucket(cat, cat))
            bb = base_buckets.setdefault(b_key, _new_bucket(b_label, cat))
            cr = crafter_buckets.setdefault(
                target.key,
                {
                    "key": target.key,
                    "display_name": target.display_name,
                    "alias": seller_label,
                    "group": target.group,
                    "listed_count": 0,
                    "sold_count": 0,
                    "fast_sold_count": 0,
                    "sold_divs": [],
                    "top_bases": Counter(),
                    "top_cats": Counter(),
                },
            )

            cb["listed_count"] += 1
            bb["listed_count"] += 1
            cr["listed_count"] += 1
            cr["top_bases"][b_label] += 1
            cr["top_cats"][cat] += 1
            cb["sellers"][seller_label] += 1
            bb["sellers"][seller_label] += 1

            if div_val is not None:
                cb["listed_divs"].append(div_val)
                bb["listed_divs"].append(div_val)
            if isinstance(item.get("ilvl"), int):
                bb["ilvls"].append(item["ilvl"])

            for m in item.get("mods") or []:
                tmpl = normalize_mod_template(str(m))
                if tmpl:
                    cb["listed_mods"][tmpl] += 1
                    bb["listed_mods"][tmpl] += 1
                    global_listed_mods[tmpl] += 1

        # 2. Confirmed sold listings
        for item in target.sold_listings:
            if not isinstance(item, dict) or item.get("sale_status") != "sold":
                continue
            div_val = _listing_divine(item, rates)
            if not _passes_item_filter(item, div_val):
                continue
            total_sold += 1
            dur = item.get("duration_seconds")
            is_fast = isinstance(dur, int) and dur <= 7200
            is_high = item.get("sale_confidence") == "high"
            if is_fast:
                total_fast_sold += 1
            if is_high:
                total_high_conf += 1
            if isinstance(dur, int):
                all_sold_durations.append(dur)

            cat = infer_item_category(item)
            b_key, b_label = extract_item_base_label(item)
            cb = cat_buckets.setdefault(cat, _new_bucket(cat, cat))
            bb = base_buckets.setdefault(b_key, _new_bucket(b_label, cat))
            cr = crafter_buckets.setdefault(
                target.key,
                {
                    "key": target.key,
                    "display_name": target.display_name,
                    "alias": seller_label,
                    "group": target.group,
                    "listed_count": 0,
                    "sold_count": 0,
                    "fast_sold_count": 0,
                    "sold_divs": [],
                    "top_bases": Counter(),
                    "top_cats": Counter(),
                },
            )

            for bucket in (cb, bb):
                bucket["sold_count"] += 1
                if is_fast:
                    bucket["fast_sold_count"] += 1
                if is_high:
                    bucket["high_conf_count"] += 1
                if div_val is not None:
                    bucket["sold_divs"].append(div_val)
                if isinstance(dur, int):
                    bucket["durations"].append(dur)
                if isinstance(item.get("ilvl"), int):
                    bucket["ilvls"].append(item["ilvl"])
                bucket["sellers"][seller_label] += 2  # weight actual sellers higher
                bucket["samples"].append(
                    {
                        "item_name": item.get("item_name") or b_label,
                        "price_text": item.get("price_text") or "未标价",
                        "divine_value": round(div_val, 2) if div_val is not None else None,
                        "duration_seconds": dur if isinstance(dur, int) else None,
                        "duration_text": item.get("duration_text") or "",
                        "ilvl": item.get("ilvl"),
                        "seller": seller_label,
                        "mods": list(item.get("mods") or [])[:4],
                    }
                )

            cr["sold_count"] += 1
            if is_fast:
                cr["fast_sold_count"] += 1
            if div_val is not None:
                cr["sold_divs"].append(div_val)
            cr["top_bases"][b_label] += 2
            cr["top_cats"][cat] += 2

            for m in item.get("mods") or []:
                tmpl = normalize_mod_template(str(m))
                if tmpl:
                    cb["sold_mods"][tmpl] += 1
                    bb["sold_mods"][tmpl] += 1
                    global_sold_mods[tmpl] += 1
                    if is_fast:
                        global_fast_mods[tmpl] += 1

    def _finalize_bucket(key: str, b: dict[str, Any]) -> dict[str, Any]:
        listed_c = b["listed_count"]
        sold_c = b["sold_count"]
        denom = listed_c + sold_c
        sell_rate = round((sold_c / denom) * 100.0, 1) if denom > 0 else 0.0
        avg_sold_div = (
            round(sum(b["sold_divs"]) / len(b["sold_divs"]), 2)
            if b["sold_divs"]
            else None
        )
        avg_listed_div = (
            round(sum(b["listed_divs"]) / len(b["listed_divs"]), 2)
            if b["listed_divs"]
            else None
        )
        max_div = (
            round(max(b["sold_divs"] + b["listed_divs"]), 2)
            if (b["sold_divs"] or b["listed_divs"])
            else None
        )
        avg_dur = (
            int(sum(b["durations"]) / len(b["durations"]))
            if b["durations"]
            else None
        )
        min_dur = min(b["durations"]) if b["durations"] else None
        top_ilvl = Counter(b["ilvls"]).most_common(1)[0][0] if b["ilvls"] else None
        mod_source = b["sold_mods"] if b["sold_mods"] else b["listed_mods"]
        top_mods = [m for m, _cnt in mod_source.most_common(5)]
        top_sellers = [s for s, _cnt in b["sellers"].most_common(4)]

        # Pick best 3 sold samples: fastest + highest value.
        samples = sorted(
            b["samples"],
            key=lambda x: (
                x.get("duration_seconds") is None,
                int(x.get("duration_seconds") or 999999),
                -(float(x.get("divine_value") or 0.0)),
            ),
        )[:3]

        # Composite hotness score for ranking: favors real sales + fast sales + active supply.
        hot_score = sold_c * 5.0 + b["fast_sold_count"] * 4.0 + listed_c * 1.0
        return {
            "key": key,
            "label": b["label"],
            "category": b["category"],
            "listed_count": listed_c,
            "sold_count": sold_c,
            "fast_sold_count": b["fast_sold_count"],
            "high_conf_count": b["high_conf_count"],
            "total_volume": denom,
            "sell_through_pct": sell_rate,
            "avg_sold_divine": avg_sold_div,
            "avg_listed_divine": avg_listed_div,
            "max_divine": max_div,
            "avg_duration_seconds": avg_dur,
            "avg_duration_text": format_duration_zh(avg_dur) if avg_dur is not None else "-",
            "min_duration_text": format_duration_zh(min_dur) if min_dur is not None else "-",
            "common_ilvl": top_ilvl,
            "top_mods": top_mods,
            "top_sellers": top_sellers,
            "samples": samples,
            "hot_score": round(hot_score, 1),
        }

    categories = [_finalize_bucket(k, v) for k, v in cat_buckets.items()]
    categories.sort(
        key=lambda x: (x["sold_count"], x["fast_sold_count"], x["listed_count"]),
        reverse=True,
    )

    bases = [_finalize_bucket(k, v) for k, v in base_buckets.items()]
    bases_by_sold = sorted(
        bases,
        key=lambda x: (
            x["sold_count"],
            x["fast_sold_count"],
            x["sell_through_pct"],
            x["listed_count"],
        ),
        reverse=True,
    )[:limit_n]
    bases_by_listed = sorted(
        bases,
        key=lambda x: (x["listed_count"], x["sold_count"]),
        reverse=True,
    )[:limit_n]
    bases_by_speed = sorted(
        [b for b in bases if b["sold_count"] > 0 and b["avg_duration_seconds"] is not None],
        key=lambda x: (int(x["avg_duration_seconds"]), -x["sold_count"]),
    )[:limit_n]

    crafters: list[dict[str, Any]] = []
    for c in crafter_buckets.values():
        if c["sold_count"] == 0 and c["listed_count"] == 0:
            continue
        avg_d = (
            round(sum(c["sold_divs"]) / len(c["sold_divs"]), 2)
            if c["sold_divs"]
            else None
        )
        crafters.append(
            {
                "key": c["key"],
                "display_name": c["display_name"],
                "alias": c["alias"],
                "group": c["group"],
                "listed_count": c["listed_count"],
                "sold_count": c["sold_count"],
                "fast_sold_count": c["fast_sold_count"],
                "avg_sold_divine": avg_d,
                "top_bases": [name for name, _ in c["top_bases"].most_common(3)],
                "top_cats": [name for name, _ in c["top_cats"].most_common(3)],
            }
        )
    crafters.sort(
        key=lambda x: (x["sold_count"], x["fast_sold_count"], x["listed_count"]),
        reverse=True,
    )

    hot_mod_counter = global_sold_mods if global_sold_mods else global_listed_mods
    hot_mods = [
        {
            "mod": mod_txt,
            "sold_hits": int(global_sold_mods.get(mod_txt, 0)),
            "fast_hits": int(global_fast_mods.get(mod_txt, 0)),
            "listed_hits": int(global_listed_mods.get(mod_txt, 0)),
        }
        for mod_txt, _ in hot_mod_counter.most_common(20)
    ]

    avg_global_dur = (
        int(sum(all_sold_durations) / len(all_sold_durations))
        if all_sold_durations
        else None
    )
    seller_rankings = build_seller_volume_ranking(
        targets,
        rates=rates,
        group=group,
        price_threshold_divine=price_threshold_divine,
        craftable_only=False,
    )
    return {
        "summary": {
            "total_listed": total_listed,
            "total_sold": total_sold,
            "total_fast_sold": total_fast_sold,
            "total_high_conf": total_high_conf,
            "sell_through_pct": round((total_sold / (total_listed + total_sold)) * 100.0, 1)
            if (total_listed + total_sold) > 0
            else 0.0,
            "avg_duration_text": format_duration_zh(avg_global_dur)
            if avg_global_dur is not None
            else "-",
            "unique_bases": len(base_buckets),
            "craftable_only": craftable_only,
            "price_threshold_divine": max(0.0, float(price_threshold_divine or 1.0)),
            "total_listed_high": sum(int(r["listed_high_count"]) for r in seller_rankings),
            "total_market_listings": sum(int(r["market_total"]) for r in seller_rankings),
        },
        "categories": categories,
        "top_sold_bases": bases_by_sold,
        "top_listed_bases": bases_by_listed,
        "fastest_bases": bases_by_speed,
        "hot_mods": hot_mods,
        "top_crafters": crafters[:15],
        "seller_rankings": seller_rankings,
    }


def format_analytics_text_report(data: dict[str, Any], *, league: str = "") -> str:
    """Format analytics payload into a concise Chinese QQ / copyable crafting brief."""
    s = data.get("summary") or {}
    cats = data.get("categories") or []
    sold_bases = data.get("top_sold_bases") or []
    listed_bases = data.get("top_listed_bases") or []
    fast_bases = data.get("fastest_bases") or []
    hot_mods = data.get("hot_mods") or []

    header = f"📊 PoE2 监控实盘选品分析{f'（{league}）' if league else ''}"
    lines = [
        header,
        f"样本：在售 {s.get('total_listed', 0)} 件｜疑似成交 {s.get('total_sold', 0)} 件（2h秒卖 {s.get('total_fast_sold', 0)} 件）｜平均售出耗时 {s.get('avg_duration_text', '-')}",
    ]

    if cats:
        lines.append("\n🏷【品类销量 & 动销排行】")
        for idx, c in enumerate(cats[:6], 1):
            avg_p = f"均{c['avg_sold_divine']}D" if c.get("avg_sold_divine") else (
                f"挂均{c['avg_listed_divine']}D" if c.get("avg_listed_divine") else "-"
            )
            lines.append(
                f"{idx}. {c['label']}：售出 {c['sold_count']} / 在售 {c['listed_count']}（动销 {c['sell_through_pct']}%｜{avg_p}｜均耗时 {c['avg_duration_text']}）"
            )

    if sold_bases:
        lines.append("\n💰【卖得最多的底材 Top 8（附高频词缀）】")
        for idx, b in enumerate(sold_bases[:8], 1):
            avg_p = f"均{b['avg_sold_divine']}D" if b.get("avg_sold_divine") else "-"
            ilvl_tag = f"物等{b['common_ilvl']}" if b.get("common_ilvl") else ""
            mods_str = " / ".join(b.get("top_mods", [])[:3])
            lines.append(
                f"{idx}. {b['label']} [{b['category']}{('·' + ilvl_tag) if ilvl_tag else ''}]：售{b['sold_count']}(秒卖{b['fast_sold_count']}) / 挂{b['listed_count']}｜{avg_p}｜均{b['avg_duration_text']}"
            )
            if mods_str:
                lines.append(f"   ↳ 核心词缀：{mods_str}")

    if fast_bases:
        lines.append("\n⚡【卖得最快的底材 Top 5】")
        for idx, b in enumerate(fast_bases[:5], 1):
            avg_p = f"均{b['avg_sold_divine']}D" if b.get("avg_sold_divine") else "-"
            lines.append(
                f"{idx}. {b['label']}：平均 {b['avg_duration_text']} 售出（最快 {b['min_duration_text']}｜售{b['sold_count']}件｜{avg_p}）"
            )

    if listed_bases:
        top_l = "、".join(f"{b['label']}({b['listed_count']}件)" for b in listed_bases[:6])
        lines.append(f"\n📦【大佬上架最多】：{top_l}")

    if hot_mods:
        top_m = "、".join(f"{m['mod']}({m['sold_hits'] or m['listed_hits']})" for m in hot_mods[:6])
        lines.append(f"🔥【爆款高频词缀】：{top_m}")

    return "\n".join(lines)
