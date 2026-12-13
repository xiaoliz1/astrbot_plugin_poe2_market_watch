"""Data structures, state serialization, and batch target parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .localization import (
    ExchangeRates,
    canonical_currency,
    currency_name_zh,
    extract_item_mods,
    format_decimal_amount,
    listing_method_zh,
    localize_item_display_name,
    parse_price_threshold,
    rarity_badge,
)

from .streamer_profiles import normalize_twitch_url

SEEN_IDS_LIMIT = 2000
RECENT_LISTINGS_LIMIT = 20
KNOWN_PRICES_LIMIT = 400
SOLD_HISTORY_LIMIT = 40
COLD_STREAK_THRESHOLD = 3
DEFAULT_GROUP = "默认分组"


def normalize_account_key(account: str) -> str:
    """Canonical lookup key for a PoE2 account name (case-insensitive)."""
    return str(account or "").strip().casefold()


def clean_account_name(account: str) -> str:
    """Sanitize a PoE2 account input such as ``Fubgun#1234``."""
    return " ".join(str(account or "").strip().split())


@dataclass
class WatchTarget:
    """A monitored PoE2 player / streamer account."""

    account: str
    alias: str = ""
    group: str = DEFAULT_GROUP
    live: bool = False
    min_price_amount: float = 0.0
    min_price_currency: str = "divine"
    enabled: bool = True
    from_preset: bool = False
    owner_id: str = ""
    owner_name: str = ""
    owner_is_admin: bool = True
    twitch_url: str = ""
    specialty: str = ""

    # Persisted runtime state
    league_name: str = ""
    baseline_ready: bool = False
    seen_ids: list[str] = field(default_factory=list)
    recent_listings: list[dict[str, Any]] = field(default_factory=list)
    sold_listings: list[dict[str, Any]] = field(default_factory=list)
    missing_streaks: dict[str, int] = field(default_factory=dict)
    known_prices: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_query_id: str = ""
    last_checked_at: str | None = None
    last_listing_at: str | None = None
    last_error: str | None = None
    total_notified: int = 0
    total_sold: int = 0
    market_total: int = 0
    empty_streak: int = 0

    @property
    def is_cold(self) -> bool:
        """True when consecutive empty polls reached threshold and cache has no active items."""
        return int(self.empty_streak or 0) >= COLD_STREAK_THRESHOLD and not self.recent_listings

    @property
    def key(self) -> str:
        return normalize_account_key(self.account)

    @property
    def display_name(self) -> str:
        if self.alias and self.alias.casefold() != self.account.casefold():
            return f"{self.alias} ({self.account})"
        return self.account

    def reset_for_league(self, league: str) -> None:
        self.league_name = league
        self.baseline_ready = False
        self.seen_ids = []
        self.recent_listings = []
        self.sold_listings = []
        self.missing_streaks = {}
        self.known_prices = {}
        self.last_query_id = ""
        self.last_error = None
        self.total_sold = 0
        self.market_total = 0
        self.empty_streak = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "alias": self.alias,
            "group": self.group or DEFAULT_GROUP,
            "live": bool(self.live),
            "min_price_amount": float(self.min_price_amount or 0.0),
            "min_price_currency": self.min_price_currency or "divine",
            "enabled": bool(self.enabled),
            "from_preset": bool(self.from_preset),
            "owner_id": self.owner_id,
            "owner_name": self.owner_name,
            "owner_is_admin": bool(self.owner_is_admin),
            "twitch_url": self.twitch_url,
            "specialty": self.specialty,
            "league_name": self.league_name,
            "baseline_ready": bool(self.baseline_ready),
            "seen_ids": self.seen_ids[:SEEN_IDS_LIMIT],
            "recent_listings": self.recent_listings[:RECENT_LISTINGS_LIMIT],
            "sold_listings": self.sold_listings[:SOLD_HISTORY_LIMIT],
            "missing_streaks": dict(list(self.missing_streaks.items())[:RECENT_LISTINGS_LIMIT * 2]),
            "known_prices": dict(list(self.known_prices.items())[-KNOWN_PRICES_LIMIT:]),
            "last_query_id": self.last_query_id,
            "last_checked_at": self.last_checked_at,
            "last_listing_at": self.last_listing_at,
            "last_error": self.last_error,
            "total_notified": int(self.total_notified or 0),
            "total_sold": int(self.total_sold or 0),
            "market_total": int(self.market_total or 0),
            "empty_streak": int(self.empty_streak or 0),
        }

    @classmethod
    def from_dict(cls, payload: Any) -> WatchTarget | None:
        if not isinstance(payload, dict):
            return None
        account = clean_account_name(payload.get("account", ""))
        if not account:
            return None
        seen_raw = payload.get("seen_ids", [])
        seen = (
            [str(x) for x in seen_raw if x][:SEEN_IDS_LIMIT]
            if isinstance(seen_raw, list)
            else []
        )
        recent_raw = payload.get("recent_listings", [])
        recent = (
            [x for x in recent_raw if isinstance(x, dict)][:RECENT_LISTINGS_LIMIT]
            if isinstance(recent_raw, list)
            else []
        )
        sold_raw = payload.get("sold_listings", [])
        sold = (
            [x for x in sold_raw if isinstance(x, dict)][:SOLD_HISTORY_LIMIT]
            if isinstance(sold_raw, list)
            else []
        )
        ms_raw = payload.get("missing_streaks", {})
        missing_streaks: dict[str, int] = {}
        if isinstance(ms_raw, dict):
            for k, v in list(ms_raw.items())[: RECENT_LISTINGS_LIMIT * 2]:
                if isinstance(k, str) and k:
                    try:
                        cnt = int(v or 0)
                    except (TypeError, ValueError):
                        cnt = 0
                    if cnt > 0:
                        missing_streaks[k] = cnt
        kp_raw = payload.get("known_prices", {})
        known_prices: dict[str, dict[str, Any]] = {}
        if isinstance(kp_raw, dict):
            for k, v in list(kp_raw.items())[-KNOWN_PRICES_LIMIT:]:
                if isinstance(k, str) and k and isinstance(v, dict):
                    known_prices[k] = v
        try:
            min_amt = max(0.0, float(payload.get("min_price_amount", 0.0) or 0.0))
        except (TypeError, ValueError):
            min_amt = 0.0
        min_cur = canonical_currency(str(payload.get("min_price_currency", "divine")))
        if min_cur not in {"divine", "exalted", "chaos"}:
            min_cur = "divine"
        return cls(
            account=account,
            alias=str(payload.get("alias", "") or "").strip()[:40],
            group=str(payload.get("group", DEFAULT_GROUP) or DEFAULT_GROUP).strip()[:32]
            or DEFAULT_GROUP,
            live=bool(payload.get("live", False)),
            min_price_amount=min_amt,
            min_price_currency=min_cur,
            enabled=bool(payload.get("enabled", True)),
            from_preset=bool(payload.get("from_preset", False)),
            owner_id=str(payload.get("owner_id", "") or "").strip()[:80],
            owner_name=str(payload.get("owner_name", "") or "").strip()[:40],
            owner_is_admin=bool(payload.get("owner_is_admin", True)),
            twitch_url=normalize_twitch_url(payload.get("twitch_url", "")),
            specialty=str(payload.get("specialty", "") or "").strip()[:120],
            league_name=str(payload.get("league_name", "") or "").strip(),
            baseline_ready=bool(payload.get("baseline_ready", False)),
            seen_ids=seen,
            recent_listings=recent,
            sold_listings=sold,
            missing_streaks=missing_streaks,
            known_prices=known_prices,
            last_query_id=str(payload.get("last_query_id", "") or "").strip(),
            last_checked_at=str(payload["last_checked_at"])
            if payload.get("last_checked_at")
            else None,
            last_listing_at=str(payload["last_listing_at"])
            if payload.get("last_listing_at")
            else None,
            last_error=str(payload["last_error"]) if payload.get("last_error") else None,
            total_notified=int(payload.get("total_notified", 0) or 0),
            total_sold=max(0, int(payload.get("total_sold", 0) or 0)),
            market_total=max(0, int(payload.get("market_total", 0) or 0)),
            empty_streak=max(0, int(payload.get("empty_streak", 0) or 0)),
        )


@dataclass
class ChatSubscription:
    """A QQ group or private chat's notification subscription rules."""

    umo: str
    subscribe_all: bool = True
    groups: list[str] = field(default_factory=list)
    accounts: list[str] = field(default_factory=list)  # normalized account keys
    min_price_amount: float = 0.0
    min_price_currency: str = "divine"
    include_unpriced: bool = True
    owner_id: str = ""
    owner_name: str = ""
    owner_is_admin: bool = False
    chat_type: str = ""

    @property
    def inferred_chat_type(self) -> str:
        if self.chat_type in {"private", "group"}:
            return self.chat_type
        low = self.umo.casefold()
        if "friend" in low or "private" in low or "direct" in low:
            return "private"
        return "group"

    @property
    def display_label(self) -> str:
        prefix = "私聊" if self.inferred_chat_type == "private" else "群聊"
        tail = self.umo.rsplit(":", 1)[-1] if ":" in self.umo else self.umo
        if self.owner_name:
            return f"{prefix}·{self.owner_name}({tail})"
        return f"{prefix}·{tail}"

    def matches_target(self, target: WatchTarget) -> bool:
        if self.subscribe_all:
            return True
        if target.key in {normalize_account_key(a) for a in self.accounts}:
            return True
        if target.group.casefold() in {g.casefold() for g in self.groups}:
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "umo": self.umo,
            "subscribe_all": bool(self.subscribe_all),
            "groups": sorted({g.strip() for g in self.groups if g.strip()}),
            "accounts": sorted({normalize_account_key(a) for a in self.accounts if a.strip()}),
            "min_price_amount": float(self.min_price_amount or 0.0),
            "min_price_currency": self.min_price_currency or "divine",
            "include_unpriced": bool(self.include_unpriced),
            "owner_id": self.owner_id,
            "owner_name": self.owner_name,
            "owner_is_admin": bool(self.owner_is_admin),
            "chat_type": self.inferred_chat_type,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> ChatSubscription | None:
        if not isinstance(payload, dict):
            return None
        umo = str(payload.get("umo", "") or "").strip()
        if not umo:
            return None
        groups = [
            str(g).strip()
            for g in payload.get("groups", [])
            if isinstance(g, str) and g.strip()
        ]
        accounts = [
            normalize_account_key(a)
            for a in payload.get("accounts", [])
            if isinstance(a, str) and a.strip()
        ]
        try:
            min_amt = max(0.0, float(payload.get("min_price_amount", 0.0) or 0.0))
        except (TypeError, ValueError):
            min_amt = 0.0
        min_cur = canonical_currency(str(payload.get("min_price_currency", "divine")))
        if min_cur not in {"divine", "exalted", "chaos"}:
            min_cur = "divine"
        return cls(
            umo=umo,
            subscribe_all=bool(payload.get("subscribe_all", True)),
            groups=sorted(set(groups)),
            accounts=sorted(set(accounts)),
            min_price_amount=min_amt,
            min_price_currency=min_cur,
            include_unpriced=bool(payload.get("include_unpriced", True)),
            owner_id=str(payload.get("owner_id", "") or "").strip()[:80],
            owner_name=str(payload.get("owner_name", "") or "").strip()[:40],
            owner_is_admin=bool(payload.get("owner_is_admin", False)),
            chat_type=str(payload.get("chat_type", "") or "").strip()[:16],
        )


def normalize_fetched_listing(
    entry: dict[str, Any],
    *,
    target: WatchTarget,
    league: str,
    query_id: str,
    rates: ExchangeRates,
    max_mods: int = 24,
    region: str = "international",
) -> dict[str, Any] | None:
    """Convert raw PoE2 ``/api/trade2/fetch`` entry into a compact serializable dict."""
    if not isinstance(entry, dict):
        return None
    listing_id = str(entry.get("id", "") or "").strip()
    item = entry.get("item") if isinstance(entry.get("item"), dict) else {}
    listing = entry.get("listing") if isinstance(entry.get("listing"), dict) else {}
    if not listing_id:
        listing_id = str(item.get("id", "") or "").strip()
    if not listing_id:
        return None

    price = listing.get("price") if isinstance(listing.get("price"), dict) else {}
    raw_amount = price.get("amount")
    try:
        price_amount = float(raw_amount) if raw_amount is not None else None
    except (TypeError, ValueError):
        price_amount = None
    price_currency = str(price.get("currency", "") or "").strip()
    price_type = str(price.get("type", "") or "").strip()

    if price_amount is not None and price_currency:
        price_text = f"{format_decimal_amount(price_amount)} {currency_name_zh(price_currency)}"
        if price_type == "~price":
            price_text += "（一口价）"
    else:
        price_text = "未标价"

    divine_val = rates.to_divine(price_amount, price_currency)
    exalted_val = rates.to_exalted(price_amount, price_currency)
    emoji, rarity_zh = rarity_badge(item)
    icon_url = str(item.get("icon", "") or "").strip()
    if not icon_url.startswith(("https://", "http://")):
        icon_url = ""

    account_info = (
        listing.get("account") if isinstance(listing.get("account"), dict) else {}
    )
    seller_account = str(account_info.get("name", "") or target.account).strip()
    last_char = str(account_info.get("lastCharacterName", "") or "").strip()

    return {
        "id": listing_id,
        "account": seller_account,
        "character": last_char,
        "alias": target.alias,
        "group": target.group,
        "region": region,
        "league": league,
        "query_id": query_id,
        "item_name": localize_item_display_name(item),
        "raw_name": str(item.get("name", "") or "").strip(),
        "raw_type": str(item.get("typeLine", "") or item.get("baseType", "") or "").strip(),
        "rarity_emoji": emoji,
        "rarity_zh": rarity_zh,
        "ilvl": int(item["ilvl"]) if isinstance(item.get("ilvl"), int) else None,
        "corrupted": bool(item.get("corrupted", False)),
        "price_amount": price_amount,
        "price_currency": price_currency,
        "price_text": price_text,
        "divine_value": round(divine_val, 4) if divine_val is not None else None,
        "exalted_value": round(exalted_val, 2) if exalted_val is not None else None,
        "indexed": str(listing.get("indexed", "") or "").strip(),
        "method": listing_method_zh(listing.get("method")),
        "fee": int(listing["fee"]) if isinstance(listing.get("fee"), int) else None,
        "icon": icon_url,
        "mods": extract_item_mods(item, max_mods=max_mods),
    }


def listing_meets_threshold(
    listing: dict[str, Any],
    min_amount: float,
    min_currency: str,
    rates: ExchangeRates,
    *,
    include_unpriced: bool = True,
) -> bool:
    """Return True if a normalized listing passes a minimum price filter."""
    if min_amount <= 0:
        return True
    price_amount = listing.get("price_amount")
    price_currency = str(listing.get("price_currency", "") or "")
    if price_amount is None or not price_currency:
        return False if min_amount > 0 else include_unpriced

    # Direct same-currency comparison works even if exchange rates aren't loaded yet.
    listing_canon = canonical_currency(price_currency)
    min_canon = canonical_currency(min_currency)
    if listing_canon and listing_canon == min_canon:
        return float(price_amount) >= float(min_amount)

    # Convert both to Divine equivalent via live rates.
    listing_div = listing.get("divine_value")
    if listing_div is None:
        listing_div = rates.to_divine(float(price_amount), price_currency)
    threshold_div = rates.to_divine(float(min_amount), min_currency)
    if listing_div is not None and threshold_div is not None:
        return float(listing_div) >= float(threshold_div)

    # Fallback: if rates unavailable and threshold is in divine, treat divine/mirror as passing.
    if min_canon == "divine" and listing_canon == "mirror":
        return True
    return False


_LIVE_FLAGS = {"live", "ws", "realtime", "实时", "推送"}


def parse_target_line(line: str, *, from_preset: bool = False) -> WatchTarget | None:
    """Parse one line of target definition.

    Supported formats (delimiter ``|``, ``,``, ``，``, or whitespace):
    - ``Fubgun#1234``
    - ``Fubgun#1234 | Fubgun | 热门主播 | 1d | live``
    - ``Ruetoo#5678, 猫哥, 国际主播, 50e``
    """
    stripped = str(line or "").strip()
    if not stripped or stripped.startswith("#"):
        return None

    if any(sep in stripped for sep in ("|", ",", "，", "\t")):
        tokens = [
            part.strip()
            for part in re.split(r"[|,，\t]+", stripped)
            if part.strip()
        ]
    else:
        tokens = stripped.split()

    if not tokens:
        return None

    account = clean_account_name(tokens[0])
    if not account:
        return None

    alias = ""
    group = DEFAULT_GROUP
    live = False
    min_amount = 0.0
    min_currency = "divine"
    twitch_url = ""
    specialty = ""

    positional: list[str] = []
    for token in tokens[1:]:
        low = token.casefold()
        if low in _LIVE_FLAGS:
            live = True
            continue
        if low in {"poll", "polling", "轮询"}:
            live = False
            continue
        if "=" in token:
            k, v = token.split("=", 1)
            k = k.strip().casefold()
            v = v.strip()
            if k in {"alias", "name", "别名", "昵称"}:
                alias = v[:40]
            elif k in {"group", "分组", "组"}:
                group = (v or DEFAULT_GROUP)[:32]
            elif k in {"min", "price", "门槛", "最低价"}:
                parsed = parse_price_threshold(v)
                if parsed is not None:
                    min_amount, min_currency = parsed
            elif k in {"live", "ws", "实时"}:
                live = v.casefold() in {"1", "true", "on", "yes", "是", "开"}
            elif k in {"twitch", "url", "直播间"}:
                twitch_url = normalize_twitch_url(v)
            elif k in {"note", "specialty", "desc", "特点", "方向", "备注"}:
                specialty = v[:120]
            continue
        if low.startswith(("https://", "http://", "twitch.tv/", "www.twitch.tv/")):
            normalized = normalize_twitch_url(token)
            if normalized:
                twitch_url = normalized
                continue
        parsed_price = parse_price_threshold(token)
        if parsed_price is not None and (
            any(ch.isdigit() for ch in token)
        ):
            min_amount, min_currency = parsed_price
            continue
        positional.append(token)

    if positional and not alias:
        alias = positional[0][:40]
    if len(positional) >= 2 and group == DEFAULT_GROUP:
        group = positional[1][:32]
    if len(positional) >= 3 and not specialty:
        specialty = positional[2][:120]

    return WatchTarget(
        account=account,
        alias=alias,
        group=group or DEFAULT_GROUP,
        live=live,
        min_price_amount=min_amount,
        min_price_currency=min_currency,
        from_preset=from_preset,
        twitch_url=twitch_url,
        specialty=specialty,
    )


def parse_bulk_targets(text: str, *, from_preset: bool = False) -> list[WatchTarget]:
    """Parse multiline bulk target definitions, deduplicating by account key."""
    results: dict[str, WatchTarget] = {}
    for raw_line in str(text or "").splitlines():
        target = parse_target_line(raw_line, from_preset=from_preset)
        if target is not None:
            results[target.key] = target
    return list(results.values())


def normalize_sniper_keywords(raw: Any) -> list[str]:
    """Normalize a list or delimited string of item/mod sniper keywords."""
    parts: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[\r\n,，、;；|]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, str):
                parts.extend(re.split(r"[\r\n,，、;；|]+", item))
    seen: set[str] = set()
    cleaned: list[str] = []
    for part in parts:
        kw = " ".join(part.strip().split())[:40]
        if not kw:
            continue
        low = kw.casefold()
        if low in seen:
            continue
        seen.add(low)
        cleaned.append(kw)
        if len(cleaned) >= 60:
            break
    return cleaned


def match_sniper_keywords(
    listing: dict[str, Any], keywords: list[str] | tuple[str, ...]
) -> list[str]:
    """Return all sniper keywords matched against listing name, base type, rarity, or mods."""
    if not keywords or not isinstance(listing, dict):
        return []
    haystack = " ".join(
        [
            str(listing.get("item_name", "") or ""),
            str(listing.get("raw_name", "") or ""),
            str(listing.get("raw_type", "") or ""),
            str(listing.get("rarity_zh", "") or ""),
            " ".join(str(m) for m in (listing.get("mods") or [])),
        ]
    ).casefold()
    if not haystack.strip():
        return []
    hits: list[str] = []
    for kw in keywords:
        token = str(kw or "").strip()
        if token and token.casefold() in haystack:
            hits.append(token)
    return hits


def format_duration_zh(seconds: int | float | None) -> str:
    """Format listing lifetime in Simplified Chinese (e.g. ``18分钟``, ``2小时15分``)."""
    if seconds is None:
        return ""
    try:
        secs = max(0, int(seconds))
    except (TypeError, ValueError):
        return ""
    if secs < 60:
        return "<1分钟"
    mins = secs // 60
    if mins < 60:
        return f"{mins}分钟"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"{hours}小时{rem_mins}分" if rem_mins else f"{hours}小时"
    days = hours // 24
    rem_hours = hours % 24
    return f"{days}天{rem_hours}小时" if rem_hours else f"{days}天"


def compute_listing_duration_seconds(
    indexed_iso: str | None, gone_iso: str | None
) -> int | None:
    """Return elapsed seconds between ``indexed_iso`` and ``gone_iso`` (or None if invalid)."""
    from datetime import datetime, timezone

    raw_start = str(indexed_iso or "").strip()
    raw_end = str(gone_iso or "").strip()
    if not raw_start or not raw_end:
        return None
    try:
        s_norm = raw_start[:-1] + "+00:00" if raw_start.endswith("Z") else raw_start
        e_norm = raw_end[:-1] + "+00:00" if raw_end.endswith("Z") else raw_end
        dt_start = datetime.fromisoformat(s_norm)
        dt_end = datetime.fromisoformat(e_norm)
        if dt_start.tzinfo is None:
            dt_start = dt_start.replace(tzinfo=timezone.utc)
        if dt_end.tzinfo is None:
            dt_end = dt_end.replace(tzinfo=timezone.utc)
        return max(0, int((dt_end - dt_start).total_seconds()))
    except ValueError:
        return None


def is_likely_relist(
    old_item: dict[str, Any], candidates: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Detect whether a disappeared item was relisted/repriced under a new listing ID."""
    old_id = str(old_item.get("id", "") or "")
    old_type = str(old_item.get("raw_type") or old_item.get("item_name") or "").strip().casefold()
    old_name = str(old_item.get("raw_name") or "").strip().casefold()
    old_ilvl = old_item.get("ilvl")
    old_mods = {
        str(m).strip().casefold()
        for m in (old_item.get("mods") or [])
        if str(m).strip()
    }
    old_indexed = str(old_item.get("indexed") or "")

    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        cid = str(cand.get("id", "") or "")
        if not cid or cid == old_id:
            continue
        cand_type = str(cand.get("raw_type") or cand.get("item_name") or "").strip().casefold()
        if not old_type or cand_type != old_type:
            continue
        cand_ilvl = cand.get("ilvl")
        if old_ilvl is not None and cand_ilvl is not None and old_ilvl != cand_ilvl:
            continue
        cand_indexed = str(cand.get("indexed") or "")
        # A relist must be indexed at or after the original listing (when timestamps exist).
        if old_indexed and cand_indexed and cand_indexed < old_indexed:
            continue

        cand_name = str(cand.get("raw_name") or "").strip().casefold()
        if old_name and cand_name and old_name == cand_name:
            # Rare/Unique items with exact same name + base type + ilvl: verify mods if rare.
            if old_item.get("rarity_zh") != "传奇" or not old_mods:
                return cand

        cand_mods = {
            str(m).strip().casefold()
            for m in (cand.get("mods") or [])
            if str(m).strip()
        }
        if old_mods and cand_mods:
            inter = len(old_mods & cand_mods)
            union = len(old_mods | cand_mods)
            if union > 0 and (inter / union) >= 0.6:
                return cand
    return None
