"""Shared admin dashboard API logic and AstrBot native WebUI route registration."""

from __future__ import annotations

import copy
import logging
from typing import Any

from .analytics import (
    build_market_analytics,
    format_analytics_text_report,
    format_seller_ranking_text,
    listing_meets_divine_threshold,
)
from .item_filters import (
    POE2_SLOT_GROUPS,
    VALID_SLOT_IDS,
    compute_slot_counts,
    evaluate_item_mod_filters,
    extract_hot_mod_suggestions,
    infer_item_slot,
    item_matches_slot,
    parse_mod_exclude,
    parse_mod_rules,
)
from .localization import canonical_currency, parse_price_threshold
from .models import (
    DEFAULT_GROUP,
    WatchTarget,
    clean_account_name,
    format_duration_zh,
    match_sniper_keywords,
    normalize_account_key,
    normalize_fetched_listing,
    normalize_sniper_keywords,
    parse_bulk_targets,
)
from .poe2_client import (
    TradeApiError,
    build_item_trade_search_url,
    build_trade_search_url,
    region_label,
    server_http_base,
)
from .streamer_profiles import (
    build_poeninja_profile_url,
    lookup_streamer_profile,
    normalize_twitch_url,
)

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.admin_api")

PLUGIN_NAME = "astrbot_plugin_poe2_market_watch"


class AdminApiError(RuntimeError):
    """Expected API error with an HTTP status code."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class MarketAdminService:
    """Business logic shared by AstrBot native Plugin View APIs and optional standalone WebUI."""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    def _serialize_target(
        self,
        target: WatchTarget,
        active_live: set[str],
        subscriptions: list[ChatSubscription] | None = None,
    ) -> dict[str, Any]:
        league = target.league_name
        if ":" in league and league.split(":", 1)[0] in {"cn", "international"}:
            league = league.split(":", 1)[1]
        region = self.plugin._engine.configured_region()
        if target.recent_listings:
            region = str(target.recent_listings[0].get("region") or region)

        subs_list = (
            subscriptions
            if subscriptions is not None
            else list(self.plugin._subscriptions.values())
        )
        matched_subs: list[dict[str, Any]] = []
        has_admin_sub = False
        has_other_sub = False
        for sub in subs_list:
            if not sub.matches_target(target):
                continue
            if sub.subscribe_all:
                match_type = "all"
            elif target.key in {normalize_account_key(a) for a in sub.accounts}:
                match_type = "account"
            else:
                match_type = "group"
            if sub.owner_is_admin:
                has_admin_sub = True
            else:
                has_other_sub = True
            matched_subs.append(
                {
                    "umo": sub.umo,
                    "label": sub.display_label,
                    "owner_name": sub.owner_name,
                    "owner_is_admin": bool(sub.owner_is_admin),
                    "chat_type": sub.inferred_chat_type,
                    "match_type": match_type,
                }
            )

        owner_name = target.owner_name or ("管理员" if target.owner_is_admin else "群友")
        owner_label = (
            "⭐ 我的 / 管理员" if target.owner_is_admin else f"👤 {owner_name}"
        )
        default_twitch, default_specialty = lookup_streamer_profile(
            target.account, target.alias
        )
        effective_twitch = target.twitch_url or default_twitch
        effective_specialty = target.specialty or default_specialty
        rates = self.plugin._engine.current_rates
        sold_only = [
            x
            for x in target.sold_listings
            if isinstance(x, dict) and x.get("sale_status") == "sold"
        ]
        sold_divs = [
            d
            for x in sold_only
            if (d := self._listing_divine_value(x, rates)) is not None and d < 999999
        ]
        fast_sold_count = sum(
            1
            for x in sold_only
            if isinstance(x.get("duration_seconds"), int)
            and x["duration_seconds"] <= 7200
        )
        listed_ge_1d = sum(
            1
            for x in target.recent_listings
            if isinstance(x, dict) and listing_meets_divine_threshold(x, 1.0, rates)
        )
        listed_ge_5d = sum(
            1
            for x in target.recent_listings
            if isinstance(x, dict) and listing_meets_divine_threshold(x, 5.0, rates)
        )
        sold_ge_1d = sum(
            1 for x in sold_only if listing_meets_divine_threshold(x, 1.0, rates)
        )
        listed_divs = [
            d
            for x in target.recent_listings
            if isinstance(x, dict)
            and (d := self._listing_divine_value(x, rates)) is not None
            and d < 999999
        ]
        market_total = max(int(target.market_total or 0), len(target.recent_listings))
        return {
            "key": target.key,
            "account": target.account,
            "alias": target.alias,
            "display_name": target.display_name,
            "group": target.group,
            "twitch_url": effective_twitch,
            "ninja_url": build_poeninja_profile_url(target.account, region=region),
            "specialty": effective_specialty,
            "custom_twitch_url": target.twitch_url,
            "custom_specialty": target.specialty,
            "live": target.live,
            "active_live": target.key in active_live,
            "enabled": target.enabled,
            "min_price_amount": target.min_price_amount,
            "min_price_currency": target.min_price_currency,
            "owner_id": target.owner_id,
            "owner_name": owner_name,
            "owner_is_admin": bool(target.owner_is_admin),
            "owner_label": owner_label,
            "subscribers": matched_subs,
            "subscriber_count": len(matched_subs),
            "my_subscribed": bool(target.owner_is_admin or has_admin_sub),
            "other_subscribed": bool((not target.owner_is_admin) or has_other_sub),
            "baseline_ready": target.baseline_ready,
            "seen_count": len(target.seen_ids),
            "recent_count": len(target.recent_listings),
            "market_total": market_total,
            "listed_ge_1d": listed_ge_1d,
            "listed_ge_5d": listed_ge_5d,
            "max_listed_divine": round(max(listed_divs), 2) if listed_divs else None,
            "sold_count": len(sold_only),
            "sold_ge_1d": sold_ge_1d,
            "total_sold": int(target.total_sold or 0),
            "avg_sold_divine": round(sum(sold_divs) / len(sold_divs), 2) if sold_divs else None,
            "fast_sold_count": fast_sold_count,
            "total_notified": target.total_notified,
            "empty_streak": int(target.empty_streak or 0),
            "is_cold": bool(target.is_cold),
            "last_checked_at": target.last_checked_at,
            "last_listing_at": target.last_listing_at,
            "last_error": target.last_error,
            "trade_url": build_trade_search_url(
                league, target.last_query_id, region=region
            ),
        }

    async def get_overview(self) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        engine = self.plugin._engine
        region = engine.configured_region()
        league = engine.current_league
        rates = engine.current_rates
        if not league:
            try:
                ctx = await engine.refresh_league()
                league = ctx.league
                rates = ctx.rates
            except TradeApiError:
                pass

        async with self.plugin._state_lock:
            targets = list(self.plugin._targets.values())
            subs = list(self.plugin._subscriptions.values())
            enabled_count = sum(1 for t in targets if t.enabled)
            total_notified = sum(int(t.total_notified or 0) for t in targets)
            groups = sorted({t.group for t in targets if t.group})

        monitor_enabled = engine._bool_cfg("monitor_enabled", False)
        live_enabled = engine._bool_cfg("live_search_enabled", False)
        live_max = engine._int_cfg("live_search_max_accounts", 10, 1, 18)
        poll_interval = engine._int_cfg("poll_interval_seconds", 60, 30, 3600)
        require_user_session = engine._bool_cfg("require_user_session", True)

        runtime_sid = bool(engine.runtime_session_id)
        cfg_sid = bool(engine.sanitize_session_id(engine._str_cfg("poe2_session_id", "")))
        valid_pool = engine._valid_session_pool()
        user_sid_count = engine.valid_user_session_count()
        has_session = engine.has_any_configured_session()
        session_source = (
            f"会话池({len(valid_pool)}个有效 / 用户绑定{user_sid_count}个)"
            if valid_pool
            else ("runtime" if runtime_sid else ("config" if cfg_sid else "none"))
        )
        active_live = sorted(engine.active_live_keys)

        warnings: list[str] = []
        if not monitor_enabled:
            warnings.append("插件总开关 monitor_enabled 未开启（请在 AstrBot 插件设置中启用）")
        if (region == "cn" or require_user_session) and not valid_pool:
            warnings.append("尚无有效 POESESSID，请私聊机器人发送 /市集会话 <POESESSID> 或在系统页配置")
        if enabled_count == 0:
            warnings.append("尚未添加任何监控目标")
        if not subs:
            warnings.append("尚未有任何 QQ 群/私聊订阅（请在目标 QQ 群发送 /市集订阅）")
        if has_session and engine.session_invalid and not valid_pool:
            warnings.append("所有已配置的 POESESSID 均已失效，请在系统页或私聊更新")

        return {
            "monitor_enabled": monitor_enabled,
            "region": region,
            "region_label": region_label(region),
            "server_base": server_http_base(region),
            "league": league,
            "rates": {
                "divine_in_exalted": round(rates.divine_in_exalted, 2),
                "divine_in_chaos": round(rates.divine_in_chaos, 2),
            },
            "has_session": has_session,
            "valid_session_count": len(valid_pool),
            "user_session_count": user_sid_count,
            "require_user_session": require_user_session,
            "session_source": session_source,
            "session_invalid": engine.session_invalid and not valid_pool,
            "live_enabled": live_enabled,
            "live_max_accounts": live_max,
            "active_live_count": len(active_live),
            "active_live_keys": active_live,
            "live_error": engine.last_live_error,
            "league_error": self.plugin._client.last_league_error,
            "poll_interval_seconds": poll_interval,
            "price_drop_alert_enabled": engine._bool_cfg("price_drop_alert_enabled", True),
            "price_drop_min_percent": engine._int_cfg("price_drop_min_percent", 15, 1, 90),
            "fast_sell_alert_enabled": engine._bool_cfg("fast_sell_alert_enabled", False),
            "fast_sell_min_divine": engine._float_cfg("fast_sell_min_divine", 10.0),
            "fast_sell_max_minutes": engine._int_cfg("fast_sell_max_minutes", 120, 5, 1440),
            "rate_limit_search": self.plugin._rate_limiter.status_summary("search"),
            "rate_limit_fetch": self.plugin._rate_limiter.status_summary("fetch"),
            "total_targets": len(targets),
            "enabled_targets": enabled_count,
            "cold_targets": sum(1 for t in targets if t.enabled and t.is_cold),
            "sniper_keywords": list(getattr(self.plugin, "_sniper_keywords", []) or []),
            "saved_filters": copy.deepcopy(
                getattr(self.plugin, "_saved_filters", {"default": None, "presets": []})
            ),
            "total_subscriptions": len(subs),
            "total_notified": total_notified,
            "total_sold": sum(int(t.total_sold or 0) for t in targets),
            "groups": groups,
            "slot_groups": POE2_SLOT_GROUPS,
            "warnings": warnings,
        }

    async def refresh_league(self) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        try:
            ctx = await self.plugin._engine.refresh_league(force=True)
            self.plugin._engine.trigger_reconcile()
            return {
                "league": ctx.league,
                "region": ctx.region,
                "rates": {
                    "divine_in_exalted": round(ctx.rates.divine_in_exalted, 2),
                    "divine_in_chaos": round(ctx.rates.divine_in_chaos, 2),
                },
            }
        except TradeApiError as exc:
            raise AdminApiError(str(exc), status_code=502) from exc

    async def set_session(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        action = str(body.get("action", "set") or "set").strip().lower()
        if action == "clear":
            self.plugin._engine.set_runtime_session_id("")
            await self.plugin.put_kv_data("market_watch_runtime_session", "")
            self.plugin._engine.trigger_reconcile()
            return {"message": "已清除运行时 POESESSID"}

        raw_sid = str(body.get("session_id", "") or "").strip()
        cleaned = self.plugin._engine.set_runtime_session_id(raw_sid)
        if not cleaned:
            raise AdminApiError("POESESSID 格式无效", status_code=400)
        await self.plugin.put_kv_data("market_watch_runtime_session", cleaned)
        self.plugin._engine.trigger_reconcile()
        return {"message": "已更新 POESESSID 并重新触发监听"}

    async def list_targets(self) -> list[dict[str, Any]]:
        await self.plugin._ensure_state_loaded()
        active_live = self.plugin._engine.active_live_keys
        async with self.plugin._state_lock:
            subs = list(self.plugin._subscriptions.values())
            return [
                self._serialize_target(t, active_live, subs)
                for t in sorted(
                    self.plugin._targets.values(),
                    key=lambda x: (
                        not x.owner_is_admin,
                        x.owner_name.casefold(),
                        x.group,
                        (x.alias or x.account).casefold(),
                    ),
                )
            ]

    async def upsert_target(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        account = clean_account_name(body.get("account", ""))
        if not account:
            raise AdminApiError("账号不能为空", status_code=400)

        alias = str(body.get("alias", "") or "").strip()[:40]
        group = (
            str(body.get("group", DEFAULT_GROUP) or DEFAULT_GROUP).strip()[:32]
            or DEFAULT_GROUP
        )
        live = bool(body.get("live", False))
        enabled = bool(body.get("enabled", True))
        try:
            min_amt = max(0.0, float(body.get("min_price_amount", 0.0) or 0.0))
        except (TypeError, ValueError):
            min_amt = 0.0
        min_cur = canonical_currency(str(body.get("min_price_currency", "divine")))
        if min_cur not in {"divine", "exalted", "chaos"}:
            min_cur = "divine"
        owner_is_admin = bool(body.get("owner_is_admin", True))
        owner_name = str(body.get("owner_name", "") or "").strip()[:40]
        if not owner_name:
            owner_name = "管理员" if owner_is_admin else "群友"
        owner_id = str(body.get("owner_id", "") or "").strip()[:80] or (
            "admin" if owner_is_admin else f"other:{owner_name}"
        )
        twitch_url = normalize_twitch_url(body.get("twitch_url", ""))
        specialty = str(body.get("specialty", "") or "").strip()[:120]

        key = normalize_account_key(account)
        async with self.plugin._state_lock:
            self.plugin._deleted_presets.discard(key)
            existed = self.plugin._targets.get(key)
            if existed is not None:
                existed.account = account
                existed.alias = alias
                existed.group = group
                existed.live = live
                existed.enabled = enabled
                existed.min_price_amount = min_amt
                existed.min_price_currency = min_cur
                existed.from_preset = False
                if "twitch_url" in body:
                    existed.twitch_url = twitch_url
                if "specialty" in body:
                    existed.specialty = specialty
                if "owner_is_admin" in body:
                    existed.owner_is_admin = owner_is_admin
                if "owner_name" in body:
                    existed.owner_name = owner_name
                if "owner_id" in body:
                    existed.owner_id = owner_id
                saved_target = copy.deepcopy(existed)
            else:
                target = WatchTarget(
                    account=account,
                    alias=alias,
                    group=group,
                    live=live,
                    enabled=enabled,
                    min_price_amount=min_amt,
                    min_price_currency=min_cur,
                    owner_id=owner_id,
                    owner_name=owner_name,
                    owner_is_admin=owner_is_admin,
                    twitch_url=twitch_url,
                    specialty=specialty,
                )
                self.plugin._targets[key] = target
                saved_target = copy.deepcopy(target)
            subs = list(self.plugin._subscriptions.values())
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("持久化保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return self._serialize_target(
            saved_target, self.plugin._engine.active_live_keys, subs
        )

    async def bulk_targets(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        text = str(body.get("text", "") or "")
        parsed = parse_bulk_targets(text, from_preset=False)
        if not parsed:
            raise AdminApiError("未解析到有效的账号行", status_code=400)

        owner_is_admin = bool(body.get("owner_is_admin", True))
        owner_name = str(body.get("owner_name", "") or "").strip()[:40] or (
            "管理员" if owner_is_admin else "群友"
        )
        owner_id = "admin" if owner_is_admin else f"other:{owner_name}"

        added = 0
        updated = 0
        async with self.plugin._state_lock:
            for item in parsed:
                self.plugin._deleted_presets.discard(item.key)
                item.owner_id = owner_id
                item.owner_name = owner_name
                item.owner_is_admin = owner_is_admin
                existed = self.plugin._targets.get(item.key)
                if existed is None:
                    self.plugin._targets[item.key] = item
                    added += 1
                else:
                    if item.alias:
                        existed.alias = item.alias
                    if item.group != DEFAULT_GROUP or not existed.group:
                        existed.group = item.group
                    existed.live = item.live
                    if item.min_price_amount > 0:
                        existed.min_price_amount = item.min_price_amount
                        existed.min_price_currency = item.min_price_currency
                    if item.twitch_url:
                        existed.twitch_url = item.twitch_url
                    if item.specialty:
                        existed.specialty = item.specialty
                    existed.enabled = True
                    existed.from_preset = False
                    updated += 1
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("批量保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return {"added": added, "updated": updated}

    async def edit_target(self, key_raw: str, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(key_raw or body.get("key", ""))
        if not key:
            raise AdminApiError("缺少目标账号 key", status_code=400)
        async with self.plugin._state_lock:
            target = self.plugin._targets.get(key)
            if target is None:
                raise AdminApiError("目标不存在", status_code=404)
            if "alias" in body:
                target.alias = str(body["alias"] or "").strip()[:40]
            if "group" in body:
                target.group = (
                    str(body["group"] or DEFAULT_GROUP).strip()[:32] or DEFAULT_GROUP
                )
            if "live" in body:
                target.live = bool(body["live"])
            if "enabled" in body:
                target.enabled = bool(body["enabled"])
            if "min_price_amount" in body:
                try:
                    target.min_price_amount = max(
                        0.0, float(body["min_price_amount"] or 0.0)
                    )
                except (TypeError, ValueError):
                    pass
            if "min_price_currency" in body:
                cur = canonical_currency(str(body["min_price_currency"]))
                if cur in {"divine", "exalted", "chaos"}:
                    target.min_price_currency = cur
            if "owner_is_admin" in body:
                target.owner_is_admin = bool(body["owner_is_admin"])
                if target.owner_is_admin and not str(body.get("owner_name", "") or "").strip():
                    target.owner_name = "管理员"
                    target.owner_id = "admin"
            if "owner_name" in body:
                oname = str(body["owner_name"] or "").strip()[:40]
                if oname:
                    target.owner_name = oname
                    if not target.owner_is_admin:
                        target.owner_id = f"other:{oname}"
            if "twitch_url" in body:
                target.twitch_url = normalize_twitch_url(body["twitch_url"])
            if "specialty" in body:
                target.specialty = str(body["specialty"] or "").strip()[:120]
            target.from_preset = False
            snapshot = copy.deepcopy(target)
            subs = list(self.plugin._subscriptions.values())
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return self._serialize_target(
            snapshot, self.plugin._engine.active_live_keys, subs
        )

    async def delete_target(self, key_raw: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(key_raw)
        if not key:
            raise AdminApiError("缺少目标账号 key", status_code=400)
        async with self.plugin._state_lock:
            removed = self.plugin._targets.pop(key, None)
            if removed is None and key_raw in self.plugin._targets:
                removed = self.plugin._targets.pop(key_raw, None)
                key = key_raw
            if removed is None:
                raise AdminApiError("目标不存在", status_code=404)
            self.plugin._deleted_presets.add(key)
            for sub in self.plugin._subscriptions.values():
                if key in sub.accounts:
                    sub.accounts = [a for a in sub.accounts if a != key]
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("删除保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return {"deleted": key}

    async def check_target(self, key_raw: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(key_raw)
        if not key:
            raise AdminApiError("缺少目标账号 key", status_code=400)
        async with self.plugin._state_lock:
            if key not in self.plugin._targets:
                raise AdminApiError("目标不存在", status_code=404)

        try:
            ctx = await self.plugin._engine.refresh_league()
            await self.plugin._engine.poll_target(key, ctx=ctx, refresh_recent=True)
        except TradeApiError as exc:
            raise AdminApiError(str(exc), status_code=502) from exc

        async with self.plugin._state_lock:
            target = copy.deepcopy(self.plugin._targets.get(key))
        if target is None:
            raise AdminApiError("目标已被删除", status_code=404)
        if target.last_error:
            raise AdminApiError(target.last_error, status_code=502)
        return {
            "target": self._serialize_target(target, self.plugin._engine.active_live_keys),
            "listings": target.recent_listings,
        }

    @staticmethod
    def _listing_divine_value(item: dict[str, Any], rates: Any) -> float | None:
        raw_div = item.get("divine_value")
        if isinstance(raw_div, (int, float)):
            return float(raw_div)
        amt = item.get("price_amount")
        cur = str(item.get("price_currency", "") or "")
        if amt is None or not cur:
            return None
        try:
            famt = float(amt)
        except (TypeError, ValueError):
            return None
        ccur = canonical_currency(cur)
        if ccur == "divine":
            return famt
        converted = rates.to_divine(famt, cur) if rates is not None else None
        if converted is not None:
            return float(converted)
        if ccur == "mirror":
            # Ensure Mirror listings always sort above normal Divine listings even without mirror rate.
            return famt * 1_000_000.0
        return None

    async def get_feed(
        self,
        *,
        group: str = "",
        account: str = "",
        rarity: str = "",
        q: str = "",
        currency: str = "",
        sort: str = "time_desc",
        min_divine: float = 0.0,
        owner: str = "",
        sniper_only: bool = False,
        status: str = "",
        slot: str = "",
        mod_mode: str = "and",
        mod_rules: Any = None,
        mod_exclude: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        group_filter = str(group or "").strip().casefold()
        account_filter = normalize_account_key(account)
        rarity_filter = str(rarity or "").strip().casefold()
        search_q = str(q or "").strip().casefold()
        owner_filter = str(owner or "").strip()
        owner_low = owner_filter.casefold()
        status_filter = str(status or "").strip().casefold()
        slot_filter = str(slot or "").strip().lower()
        if slot_filter not in VALID_SLOT_IDS:
            slot_filter = ""
        parsed_mod_rules = parse_mod_rules(mod_rules)
        parsed_mod_exclude = parse_mod_exclude(mod_exclude)
        eff_mod_mode = "or" if str(mod_mode or "and").strip().lower() == "or" else "and"
        currency_filter = canonical_currency(currency) if str(currency or "").strip() else ""
        sort_mode = str(sort or "time_desc").strip().lower()
        if sort_mode not in {"time_desc", "time_asc", "price_desc", "price_asc"}:
            sort_mode = "time_desc"
        try:
            min_div_val = max(0.0, float(min_divine or 0.0))
        except (TypeError, ValueError):
            min_div_val = 0.0
        safe_limit = max(1, min(200, int(limit or 60)))

        default_region = self.plugin._engine.configured_region()
        rates = self.plugin._engine.current_rates
        sniper_keywords = list(getattr(self.plugin, "_sniper_keywords", []) or [])
        sniper_hit_total = 0
        pre_slot_listings: list[dict[str, Any]] = []
        slot_matched_listings: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        async with self.plugin._state_lock:
            for target in self.plugin._targets.values():
                if owner_low == "mine" and not target.owner_is_admin:
                    continue
                if owner_low == "others" and target.owner_is_admin:
                    continue
                if (
                    owner_filter
                    and owner_low not in {"mine", "others"}
                    and target.owner_id != owner_filter
                    and target.owner_name.casefold() != owner_low
                ):
                    continue
                if group_filter and target.group.casefold() != group_filter:
                    continue
                if account_filter and target.key != account_filter:
                    continue
                source_rows: list[tuple[dict[str, Any], str]] = []
                if status_filter != "sold":
                    for row in target.recent_listings:
                        if isinstance(row, dict):
                            source_rows.append((row, "active"))
                if status_filter in {"", "all", "sold"}:
                    for row in target.sold_listings:
                        if isinstance(row, dict) and row.get("sale_status") == "sold":
                            source_rows.append((row, "sold"))
                for listing, default_status in source_rows:
                    if (
                        rarity_filter
                        and str(listing.get("rarity_zh", "")).casefold() != rarity_filter
                    ):
                        continue
                    if currency_filter:
                        item_cur = canonical_currency(str(listing.get("price_currency", "") or ""))
                        if item_cur != currency_filter:
                            continue
                    div_val = self._listing_divine_value(listing, rates)
                    if min_div_val > 0 and (div_val is None or div_val < min_div_val):
                        continue
                    default_twitch, default_specialty = lookup_streamer_profile(
                        target.account, target.alias
                    )
                    eff_twitch = target.twitch_url or default_twitch
                    eff_specialty = target.specialty or default_specialty
                    if search_q:
                        haystack = " ".join(
                            [
                                str(listing.get("item_name", "")),
                                str(listing.get("account", "")),
                                str(target.alias),
                                eff_specialty,
                                " ".join(listing.get("mods") or []),
                            ]
                        ).casefold()
                        if search_q not in haystack:
                            continue
                    pre_slot_listings.append(listing)
                    if slot_filter and not item_matches_slot(listing, slot_filter):
                        continue
                    slot_matched_listings.append(listing)
                    mod_ok, matched_mod_indices = evaluate_item_mod_filters(
                        listing,
                        mod_rules=parsed_mod_rules,
                        mod_mode=eff_mod_mode,
                        mod_exclude=parsed_mod_exclude,
                    )
                    if not mod_ok:
                        continue
                    enriched = dict(listing)
                    enriched["sale_status"] = str(enriched.get("sale_status") or default_status)
                    sniper_hits = match_sniper_keywords(enriched, sniper_keywords)
                    if sniper_hits:
                        sniper_hit_total += 1
                    if sniper_only and not sniper_hits:
                        continue
                    enriched["sniper_hits"] = sniper_hits
                    enriched["matched_mod_indices"] = matched_mod_indices
                    enriched["item_slot"] = infer_item_slot(listing)
                    enriched["target_key"] = target.key
                    enriched["display_seller"] = target.display_name
                    enriched["group"] = target.group
                    enriched["twitch_url"] = eff_twitch
                    enriched["ninja_url"] = build_poeninja_profile_url(
                        target.account, region=default_region
                    )
                    enriched["specialty"] = eff_specialty
                    if enriched.get("divine_value") is None and div_val is not None:
                        enriched["divine_value"] = round(div_val, 4)
                    enriched["_sort_divine"] = div_val
                    reg = str(enriched.get("region") or default_region)
                    lg = str(enriched.get("league") or target.league_name or "")
                    if ":" in lg and lg.split(":", 1)[0] in {"cn", "international"}:
                        lg = lg.split(":", 1)[1]
                    enriched["trade_url"] = build_trade_search_url(
                        lg,
                        str(enriched.get("query_id") or target.last_query_id),
                        region=reg,
                    )
                    enriched["item_trade_url"] = build_item_trade_search_url(
                        lg, enriched, account=target.account, region=reg
                    )
                    items.append(enriched)

        if sort_mode == "time_asc":
            items.sort(key=lambda x: (str(x.get("indexed") or "") == "", str(x.get("indexed") or "")))
        elif sort_mode == "price_desc":
            # Priced items highest-first, unpriced items last; tie-break by newest indexed.
            items.sort(key=lambda x: str(x.get("indexed") or ""), reverse=True)
            items.sort(
                key=lambda x: (
                    x.get("_sort_divine") is not None,
                    float(x.get("_sort_divine") or 0.0),
                ),
                reverse=True,
            )
        elif sort_mode == "price_asc":
            # Priced items lowest-first, unpriced items last; tie-break by newest indexed.
            items.sort(key=lambda x: str(x.get("indexed") or ""), reverse=True)
            items.sort(
                key=lambda x: (
                    x.get("_sort_divine") is None,
                    float(x.get("_sort_divine") or 0.0),
                )
            )
        else:
            items.sort(key=lambda x: str(x.get("indexed") or ""), reverse=True)

        result_items = []
        for item in items[:safe_limit]:
            item.pop("_sort_divine", None)
            result_items.append(item)
        return {
            "items": result_items,
            "total": len(items),
            "sort": sort_mode,
            "currency": currency_filter,
            "sniper_keywords": sniper_keywords,
            "sniper_hit_count": sniper_hit_total,
            "slot_counts": compute_slot_counts(pre_slot_listings),
            "hot_mods": extract_hot_mod_suggestions(slot_matched_listings, limit=16),
        }

    async def get_sniper_keywords(self) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        async with self.plugin._state_lock:
            kws = list(getattr(self.plugin, "_sniper_keywords", []) or [])
        return {"keywords": kws}

    async def set_sniper_keywords(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        raw = body.get("keywords", "")
        cleaned = normalize_sniper_keywords(raw)
        async with self.plugin._state_lock:
            self.plugin._sniper_keywords = cleaned
            ok = await self.plugin._save_state_locked()
        if not ok:
            raise AdminApiError("保存狙击关键词失败", status_code=500)
        return {"keywords": cleaned, "count": len(cleaned)}

    async def get_sold_feed(
        self,
        *,
        group: str = "",
        account: str = "",
        q: str = "",
        confidence: str = "",
        fast_only: bool = False,
        include_relisted: bool = False,
        min_divine: float = 0.0,
        sort: str = "sold_desc",
        slot: str = "",
        mod_mode: str = "and",
        mod_rules: Any = None,
        mod_exclude: str = "",
        limit: int = 80,
    ) -> dict[str, Any]:
        """Return inferred sold / relisted items and hot-seller analytics."""
        await self.plugin._ensure_state_loaded()
        group_filter = str(group or "").strip().casefold()
        account_filter = normalize_account_key(account)
        search_q = str(q or "").strip().casefold()
        conf_filter = str(confidence or "").strip().casefold()
        slot_filter = str(slot or "").strip().lower()
        if slot_filter not in VALID_SLOT_IDS:
            slot_filter = ""
        parsed_mod_rules = parse_mod_rules(mod_rules)
        parsed_mod_exclude = parse_mod_exclude(mod_exclude)
        eff_mod_mode = "or" if str(mod_mode or "and").strip().lower() == "or" else "and"
        sort_mode = str(sort or "sold_desc").strip().lower()
        if sort_mode not in {"sold_desc", "duration_asc", "price_desc"}:
            sort_mode = "sold_desc"
        try:
            min_div_val = max(0.0, float(min_divine or 0.0))
        except (TypeError, ValueError):
            min_div_val = 0.0
        safe_limit = max(1, min(200, int(limit or 80)))

        default_region = self.plugin._engine.configured_region()
        rates = self.plugin._engine.current_rates
        sniper_keywords = list(getattr(self.plugin, "_sniper_keywords", []) or [])

        pre_slot_listings: list[dict[str, Any]] = []
        slot_matched_listings: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        stat_sold_count = 0
        stat_high_conf = 0
        stat_fast_sell = 0
        stat_durations: list[int] = []
        stat_top_divine = 0.0

        async with self.plugin._state_lock:
            for target in self.plugin._targets.values():
                if group_filter and target.group.casefold() != group_filter:
                    continue
                if account_filter and target.key != account_filter:
                    continue
                default_twitch, default_specialty = lookup_streamer_profile(
                    target.account, target.alias
                )
                eff_twitch = target.twitch_url or default_twitch
                eff_specialty = target.specialty or default_specialty

                for row in target.sold_listings:
                    if not isinstance(row, dict):
                        continue
                    s_status = str(row.get("sale_status") or "sold")
                    if not include_relisted and s_status != "sold":
                        continue
                    s_conf = str(row.get("sale_confidence") or "medium")
                    if conf_filter == "high" and s_conf != "high":
                        continue
                    dur_secs = row.get("duration_seconds")
                    is_fast = isinstance(dur_secs, int) and dur_secs <= 7200
                    if fast_only and not is_fast:
                        continue
                    div_val = self._listing_divine_value(row, rates)
                    if min_div_val > 0 and (div_val is None or div_val < min_div_val):
                        continue
                    if search_q:
                        haystack = " ".join(
                            [
                                str(row.get("item_name", "")),
                                str(row.get("account", "")),
                                str(target.alias),
                                eff_specialty,
                                " ".join(row.get("mods") or []),
                            ]
                        ).casefold()
                        if search_q not in haystack:
                            continue
                    pre_slot_listings.append(row)
                    if slot_filter and not item_matches_slot(row, slot_filter):
                        continue
                    slot_matched_listings.append(row)
                    mod_ok, matched_mod_indices = evaluate_item_mod_filters(
                        row,
                        mod_rules=parsed_mod_rules,
                        mod_mode=eff_mod_mode,
                        mod_exclude=parsed_mod_exclude,
                    )
                    if not mod_ok:
                        continue

                    enriched = dict(row)
                    enriched["sale_status"] = s_status
                    enriched["sale_confidence"] = s_conf
                    enriched["matched_mod_indices"] = matched_mod_indices
                    enriched["item_slot"] = infer_item_slot(row)
                    enriched["target_key"] = target.key
                    enriched["display_seller"] = target.display_name
                    enriched["group"] = target.group
                    enriched["twitch_url"] = eff_twitch
                    enriched["ninja_url"] = build_poeninja_profile_url(
                        target.account, region=default_region
                    )
                    enriched["specialty"] = eff_specialty
                    enriched["sniper_hits"] = match_sniper_keywords(enriched, sniper_keywords)
                    if enriched.get("divine_value") is None and div_val is not None:
                        enriched["divine_value"] = round(div_val, 4)
                    enriched["_sort_divine"] = div_val
                    reg = str(enriched.get("region") or default_region)
                    lg = str(enriched.get("league") or target.league_name or "")
                    if ":" in lg and lg.split(":", 1)[0] in {"cn", "international"}:
                        lg = lg.split(":", 1)[1]
                    enriched["trade_url"] = build_trade_search_url(
                        lg,
                        str(enriched.get("query_id") or target.last_query_id),
                        region=reg,
                    )
                    enriched["item_trade_url"] = build_item_trade_search_url(
                        lg, enriched, account=target.account, region=reg
                    )
                    items.append(enriched)

                    if s_status == "sold":
                        stat_sold_count += 1
                        if s_conf == "high":
                            stat_high_conf += 1
                        if is_fast:
                            stat_fast_sell += 1
                        if isinstance(dur_secs, int):
                            stat_durations.append(dur_secs)
                        if div_val is not None and div_val < 999999 and div_val > stat_top_divine:
                            stat_top_divine = div_val

        if sort_mode == "duration_asc":
            items.sort(key=lambda x: str(x.get("sold_at") or ""), reverse=True)
            items.sort(
                key=lambda x: (
                    x.get("duration_seconds") is None,
                    int(x.get("duration_seconds") or 0),
                )
            )
        elif sort_mode == "price_desc":
            items.sort(key=lambda x: str(x.get("sold_at") or ""), reverse=True)
            items.sort(
                key=lambda x: (
                    x.get("_sort_divine") is not None,
                    float(x.get("_sort_divine") or 0.0),
                ),
                reverse=True,
            )
        else:
            items.sort(key=lambda x: str(x.get("sold_at") or x.get("indexed") or ""), reverse=True)

        result_items = []
        for item in items[:safe_limit]:
            item.pop("_sort_divine", None)
            result_items.append(item)

        avg_dur = (
            int(sum(stat_durations) / len(stat_durations))
            if stat_durations
            else None
        )
        return {
            "items": result_items,
            "total": len(items),
            "sort": sort_mode,
            "slot_counts": compute_slot_counts(pre_slot_listings),
            "hot_mods": extract_hot_mod_suggestions(slot_matched_listings, limit=16),
            "stats": {
                "total_sold": stat_sold_count,
                "high_conf_count": stat_high_conf,
                "fast_sell_count": stat_fast_sell,
                "avg_duration_seconds": avg_dur,
                "avg_duration_text": format_duration_zh(avg_dur) if avg_dur is not None else "-",
                "top_divine": round(stat_top_divine, 2),
            },
        }

    async def get_analytics(
        self,
        *,
        group: str = "",
        craftable_only: bool = True,
        min_divine: float = 0.0,
        price_threshold: float = 1.0,
        top_n: int = 20,
    ) -> dict[str, Any]:
        """Aggregate monitored sellers' active & sold listings into crafting selection insights."""
        await self.plugin._ensure_state_loaded()
        rates = self.plugin._engine.current_rates
        league = self.plugin._engine.current_league
        thresh = max(0.1, float(price_threshold or 1.0))
        async with self.plugin._state_lock:
            targets = list(self.plugin._targets.values())
            data = build_market_analytics(
                targets,
                rates=rates,
                group=group,
                craftable_only=craftable_only,
                min_divine=min_divine,
                price_threshold_divine=thresh,
                top_n=top_n,
            )
        data["league"] = league
        data["text_report"] = format_analytics_text_report(data, league=league)
        data["seller_ranking_text"] = format_seller_ranking_text(
            data.get("seller_rankings") or [], threshold_div=thresh, league=league
        )
        return data

    @staticmethod
    def _sanitize_filter_payload(raw: Any) -> dict[str, Any]:
        src = raw if isinstance(raw, dict) else {}
        slot_val = str(src.get("slot", "") or "").strip().lower()
        if slot_val not in VALID_SLOT_IDS:
            slot_val = ""
        mod_mode = "or" if str(src.get("mod_mode", "and") or "and").strip().lower() == "or" else "and"
        return {
            "q": str(src.get("q", "") or "").strip()[:80],
            "group": str(src.get("group", "") or "").strip()[:40],
            "owner": str(src.get("owner", "") or "").strip()[:40],
            "account": str(src.get("account", "") or "").strip()[:80],
            "rarity": str(src.get("rarity", "") or "").strip()[:20],
            "status": str(src.get("status", "") or "").strip()[:20],
            "currency": str(src.get("currency", "") or "").strip()[:20],
            "sort": str(src.get("sort", "time_desc") or "time_desc").strip()[:20],
            "min_divine": str(src.get("min_divine", "") or "").strip()[:16],
            "sniper_only": bool(src.get("sniper_only", False)),
            "slot": slot_val,
            "mod_mode": mod_mode,
            "mod_rules": parse_mod_rules(src.get("mod_rules")),
            "mod_exclude": str(src.get("mod_exclude", "") or "").strip()[:120],
        }

    @staticmethod
    def _sanitize_sold_filter_payload(raw: Any) -> dict[str, Any]:
        src = raw if isinstance(raw, dict) else {}
        sort_val = str(src.get("sort", "sold_desc") or "sold_desc").strip()[:20]
        if sort_val not in {"sold_desc", "duration_asc", "price_desc"}:
            sort_val = "sold_desc"
        slot_val = str(src.get("slot", "") or "").strip().lower()
        if slot_val not in VALID_SLOT_IDS:
            slot_val = ""
        mod_mode = "or" if str(src.get("mod_mode", "and") or "and").strip().lower() == "or" else "and"
        return {
            "q": str(src.get("q", "") or "").strip()[:80],
            "group": str(src.get("group", "") or "").strip()[:40],
            "account": str(src.get("account", "") or "").strip()[:80],
            "sort": sort_val,
            "min_divine": str(src.get("min_divine", "") or "").strip()[:16],
            "high_conf": bool(src.get("high_conf", False)),
            "fast_only": bool(src.get("fast_only", False)),
            "include_relisted": bool(src.get("include_relisted", False)),
            "slot": slot_val,
            "mod_mode": mod_mode,
            "mod_rules": parse_mod_rules(src.get("mod_rules")),
            "mod_exclude": str(src.get("mod_exclude", "") or "").strip()[:120],
        }

    async def get_saved_filters(self) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        async with self.plugin._state_lock:
            sf = getattr(self.plugin, "_saved_filters", None)
            if not isinstance(sf, dict):
                sf = {"default": None, "presets": [], "sold_default": None, "sold_presets": []}
            sf.setdefault("default", None)
            sf.setdefault("presets", [])
            sf.setdefault("sold_default", None)
            sf.setdefault("sold_presets", [])
            return copy.deepcopy(sf)

    async def save_filters(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        action = str(body.get("action", "save_default") or "save_default").strip().lower()
        scope = str(body.get("scope", "feed") or "feed").strip().lower()
        is_sold = scope == "sold"
        def_key = "sold_default" if is_sold else "default"
        presets_key = "sold_presets" if is_sold else "presets"
        sanitize_fn = self._sanitize_sold_filter_payload if is_sold else self._sanitize_filter_payload

        async with self.plugin._state_lock:
            sf = getattr(self.plugin, "_saved_filters", None)
            if not isinstance(sf, dict):
                sf = {"default": None, "presets": [], "sold_default": None, "sold_presets": []}
            sf.setdefault("default", None)
            sf.setdefault("presets", [])
            sf.setdefault("sold_default", None)
            sf.setdefault("sold_presets", [])
            presets = list(sf.get(presets_key) or [])

            if action == "clear_default":
                sf[def_key] = None
            elif action == "delete_preset":
                name = str(body.get("name", "") or "").strip()
                presets = [p for p in presets if str(p.get("name", "")).strip() != name]
                sf[presets_key] = presets
            elif action == "save_preset":
                name = str(body.get("name", "") or "").strip()[:32]
                if not name:
                    raise AdminApiError("请填写筛选方案名称", status_code=400)
                flt = sanitize_fn(body.get("filter"))
                entry = {"name": name, "filter": flt}
                presets = [p for p in presets if str(p.get("name", "")).strip() != name]
                presets.insert(0, entry)
                sf[presets_key] = presets[:20]
                if body.get("also_default"):
                    sf[def_key] = flt
            else:
                flt = sanitize_fn(body.get("filter"))
                sf[def_key] = flt

            self.plugin._saved_filters = sf
            ok = await self.plugin._save_state_locked()
            snapshot = copy.deepcopy(sf)
        if not ok:
            raise AdminApiError("保存筛选失败", status_code=500)
        return snapshot

    async def lookup_account(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        query = str(body.get("query", "") or "").strip()
        if not query:
            raise AdminApiError("请输入账号或别名", status_code=400)
        try:
            limit = max(1, min(10, int(body.get("limit", 6) or 6)))
        except (TypeError, ValueError):
            limit = 6

        async with self.plugin._state_lock:
            watched = self.plugin._find_target_locked(query)
            account_name = (
                watched.account if watched is not None else clean_account_name(query)
            )
            is_watched = watched is not None

        try:
            ctx = await self.plugin._engine.refresh_league()
            query_id, raw_entries, total = await self.plugin._engine.search_and_fetch_once(
                ctx, account_name, limit=limit
            )
        except TradeApiError as exc:
            raise AdminApiError(str(exc), status_code=502) from exc

        trade_url = build_trade_search_url(ctx.league, query_id, region=ctx.region)
        if not raw_entries and total == 0:
            return {
                "account": account_name,
                "is_watched": is_watched,
                "league": ctx.league,
                "region": ctx.region,
                "total": 0,
                "trade_url": trade_url,
                "listings": [],
            }

        temp_target = WatchTarget(account=account_name, group="商查")
        max_mods = int(self.plugin._get_config("max_mods_per_item", 4) or 4)
        listings = []
        for entry in raw_entries:
            norm = normalize_fetched_listing(
                entry,
                target=temp_target,
                league=ctx.league,
                query_id=query_id,
                rates=ctx.rates,
                max_mods=max_mods,
                region=ctx.region,
            )
            if norm is not None:
                norm["trade_url"] = trade_url
                norm["item_trade_url"] = build_item_trade_search_url(
                    ctx.league, norm, account=account_name, region=ctx.region
                )
                listings.append(norm)

        return {
            "account": account_name,
            "is_watched": is_watched,
            "league": ctx.league,
            "region": ctx.region,
            "total": total,
            "trade_url": trade_url,
            "listings": listings,
        }

    async def list_subscriptions(self) -> list[dict[str, Any]]:
        await self.plugin._ensure_state_loaded()
        async with self.plugin._state_lock:
            results: list[dict[str, Any]] = []
            for s in sorted(
                self.plugin._subscriptions.values(),
                key=lambda x: (not x.owner_is_admin, x.umo),
            ):
                row = s.to_dict()
                row["label"] = s.display_label
                results.append(row)
            return results

    async def edit_subscription(self, umo_raw: str, body: dict[str, Any]) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        umo = str(umo_raw or body.get("umo", "") or "").strip()
        if not umo:
            raise AdminApiError("缺少订阅会话 UMO", status_code=400)
        async with self.plugin._state_lock:
            sub = self.plugin._subscriptions.get(umo)
            if sub is None:
                raise AdminApiError("订阅会话不存在", status_code=404)
            if "subscribe_all" in body:
                sub.subscribe_all = bool(body["subscribe_all"])
            if "groups" in body and isinstance(body["groups"], list):
                sub.groups = sorted(
                    {str(g).strip() for g in body["groups"] if str(g).strip()}
                )
            if "accounts" in body and isinstance(body["accounts"], list):
                sub.accounts = sorted(
                    {
                        normalize_account_key(str(a))
                        for a in body["accounts"]
                        if str(a).strip()
                    }
                )
            if "threshold" in body:
                parsed = parse_price_threshold(str(body["threshold"]))
                if parsed is not None:
                    sub.min_price_amount, sub.min_price_currency = parsed
            else:
                if "min_price_amount" in body:
                    try:
                        sub.min_price_amount = max(
                            0.0, float(body["min_price_amount"] or 0.0)
                        )
                    except (TypeError, ValueError):
                        pass
                if "min_price_currency" in body:
                    cur = canonical_currency(str(body["min_price_currency"]))
                    if cur in {"divine", "exalted", "chaos"}:
                        sub.min_price_currency = cur
            if "include_unpriced" in body:
                sub.include_unpriced = bool(body["include_unpriced"])
            snapshot = sub.to_dict()
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("保存订阅失败", status_code=500)
        return snapshot

    async def delete_subscription(self, umo_raw: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        umo = str(umo_raw or "").strip()
        if not umo:
            raise AdminApiError("缺少订阅会话 UMO", status_code=400)
        async with self.plugin._state_lock:
            removed = self.plugin._subscriptions.pop(umo, None)
            if removed is None:
                raise AdminApiError("订阅会话不存在", status_code=404)
            ok = await self.plugin._save_state_locked()
        if not ok:
            raise AdminApiError("删除失败", status_code=500)
        return {"deleted": umo}

    async def test_subscription(self, umo_raw: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        umo = str(umo_raw or "").strip()
        if not umo:
            raise AdminApiError("缺少订阅会话 UMO", status_code=400)
        async with self.plugin._state_lock:
            if umo not in self.plugin._subscriptions:
                raise AdminApiError("订阅会话不存在", status_code=404)
        srv = region_label(self.plugin._engine.configured_region())
        ok = await self.plugin._send_notice_to_chat(
            umo,
            f"🔔 PoE2 主播市集监控（{srv}）后台测试推送成功！本会话推送通道正常。",
            [],
            None,
        )
        if not ok:
            raise AdminApiError("AstrBot 发送测试消息失败", status_code=502)
        return {"sent": True}

    async def list_sessions(self) -> list[dict[str, Any]]:
        """Return sanitized POESESSID session pool entries (zero raw secret exposure)."""
        await self.plugin._ensure_state_loaded()
        engine = self.plugin._engine
        rows: list[dict[str, Any]] = []

        runtime_sid = engine.sanitize_session_id(engine.runtime_session_id)
        if runtime_sid:
            fp = engine._fingerprint(runtime_sid)
            is_inv = fp in engine._invalid_admin_fps or (
                engine.session_invalid and engine._invalid_session_fp == fp
            )
            rows.append(
                {
                    "user_key": "__runtime__",
                    "owner_name": "管理员（后台/运行时）",
                    "source": "runtime",
                    "status": "invalid" if is_inv else "valid",
                    "fp_short": fp[:8],
                    "updated_at": "",
                    "can_remind": False,
                    "can_delete": True,
                }
            )

        cfg_sid = engine.sanitize_session_id(engine._str_cfg("poe2_session_id", ""))
        if cfg_sid and cfg_sid != runtime_sid:
            fp = engine._fingerprint(cfg_sid)
            is_inv = fp in engine._invalid_admin_fps or (
                engine.session_invalid and engine._invalid_session_fp == fp
            )
            rows.append(
                {
                    "user_key": "__config__",
                    "owner_name": "管理员（插件配置文件）",
                    "source": "config",
                    "status": "invalid" if is_inv else "valid",
                    "fp_short": fp[:8],
                    "updated_at": "",
                    "can_remind": False,
                    "can_delete": False,
                }
            )

        async with self.plugin._state_lock:
            items = list(self.plugin._user_sessions.items())
        for user_key, entry in sorted(
            items,
            key=lambda kv: (
                bool(kv[1].get("invalid")) if isinstance(kv[1], dict) else False,
                str(kv[1].get("owner_name", "")) if isinstance(kv[1], dict) else "",
            ),
        ):
            if not isinstance(entry, dict):
                continue
            sid = engine.sanitize_session_id(str(entry.get("session_id", "") or ""))
            if not sid:
                continue
            fp = engine._fingerprint(sid)
            is_inv = bool(entry.get("invalid")) and entry.get("invalid_fp") == fp
            private_umo = str(entry.get("private_umo", "") or "").strip()
            rows.append(
                {
                    "user_key": user_key,
                    "owner_name": str(entry.get("owner_name", "") or "群友"),
                    "source": "user",
                    "status": "invalid" if is_inv else "valid",
                    "fp_short": fp[:8],
                    "updated_at": str(entry.get("updated_at", "") or ""),
                    "can_remind": bool(private_umo),
                    "can_delete": True,
                }
            )
        return rows

    async def delete_user_session(self, user_key: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        key = str(user_key or "").strip()
        if not key:
            raise AdminApiError("缺少会话标识", status_code=400)
        if key == "__runtime__":
            return await self.set_session({"action": "clear"})
        if key == "__config__":
            raise AdminApiError("插件配置文件中的 POESESSID 请在 AstrBot 插件设置中清空", status_code=400)

        async with self.plugin._state_lock:
            removed = self.plugin._user_sessions.pop(key, None)
            if removed is None:
                raise AdminApiError("未找到该用户的会话记录", status_code=404)
            ok = await self.plugin._save_state_locked()
        if not ok:
            raise AdminApiError("保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return {"deleted": key}

    async def remind_user_session(self, user_key: str) -> dict[str, Any]:
        await self.plugin._ensure_state_loaded()
        key = str(user_key or "").strip()
        if not key:
            raise AdminApiError("缺少用户标识", status_code=400)
        async with self.plugin._state_lock:
            entry = self.plugin._user_sessions.get(key)
            if not isinstance(entry, dict):
                raise AdminApiError("未找到该用户的会话记录", status_code=404)
            private_umo = str(entry.get("private_umo", "") or "").strip()
            owner_name = str(entry.get("owner_name", "") or "群友").strip()
            is_invalid = bool(entry.get("invalid", False))
        if not private_umo:
            raise AdminApiError("该用户缺少私聊会话 UMO，无法主动私聊提醒", status_code=400)
        sent = await self.plugin._notify_user_session_invalid(
            private_umo, owner_name, proactive=not is_invalid
        )
        if not sent:
            raise AdminApiError("私聊发送失败（可能对方未加好友或拦截私聊消息）", status_code=502)
        return {"reminded": key, "owner_name": owner_name}

    async def batch_targets(self, body: dict[str, Any]) -> dict[str, Any]:
        """Apply batch enable / pause / edit / delete across multiple targets atomically."""
        await self.plugin._ensure_state_loaded()
        raw_keys = body.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            raise AdminApiError("请先勾选至少一个监控目标", status_code=400)
        keys = [normalize_account_key(str(k)) for k in raw_keys if str(k).strip()]
        keys = list(dict.fromkeys(k for k in keys if k))
        if not keys:
            raise AdminApiError("未提供有效的目标 key", status_code=400)

        action = str(body.get("action", "edit") or "edit").strip().lower()
        if action not in {"enable", "pause", "delete", "edit"}:
            raise AdminApiError(f"不支持的批量操作：{action}", status_code=400)

        parsed_threshold: tuple[float, str] | None = None
        if action == "edit" and str(body.get("threshold", "") or "").strip():
            parsed_threshold = parse_price_threshold(str(body["threshold"]))
            if parsed_threshold is None:
                raise AdminApiError(f"无法解析价格门槛：{body['threshold']}", status_code=400)

        affected = 0
        async with self.plugin._state_lock:
            for key in keys:
                target = self.plugin._targets.get(key)
                if target is None:
                    continue
                if action == "delete":
                    self.plugin._targets.pop(key, None)
                    self.plugin._deleted_presets.add(key)
                    for sub in self.plugin._subscriptions.values():
                        if key in sub.accounts:
                            sub.accounts = [a for a in sub.accounts if a != key]
                    affected += 1
                elif action == "enable":
                    target.enabled = True
                    affected += 1
                elif action == "pause":
                    target.enabled = False
                    affected += 1
                else:
                    grp = str(body.get("group", "") or "").strip()[:32]
                    if grp:
                        target.group = grp
                    if "owner_is_admin" in body and body["owner_is_admin"] is not None:
                        target.owner_is_admin = bool(body["owner_is_admin"])
                        oname = str(body.get("owner_name", "") or "").strip()[:40]
                        if target.owner_is_admin:
                            target.owner_name = oname or "管理员"
                            target.owner_id = "admin"
                        else:
                            target.owner_name = oname or "群友"
                            target.owner_id = f"other:{target.owner_name}"
                    if parsed_threshold is not None:
                        target.min_price_amount, target.min_price_currency = parsed_threshold
                    if "enabled" in body and body["enabled"] is not None:
                        target.enabled = bool(body["enabled"])
                    target.from_preset = False
                    affected += 1
            ok = await self.plugin._save_state_locked()

        if not ok:
            raise AdminApiError("批量保存失败", status_code=500)
        self.plugin._engine.trigger_reconcile()
        return {"action": action, "affected": affected}


def register_astrbot_web_apis(context: Any, service: MarketAdminService) -> int:
    """Register native AstrBot Plugin View Web APIs via ``context.register_web_api``.

    Mounted by AstrBot under ``/api/v1/plugins/extensions/astrbot_plugin_poe2_market_watch/*``,
    automatically secured by AstrBot's built-in dashboard auth and called from
    ``views/dashboard/index.html`` via ``window.AstrBotPluginView``.
    """
    register_fn = getattr(context, "register_web_api", None)
    if not callable(register_fn):
        return 0

    try:
        from astrbot.api.web import error_response, json_response, request as web_request
    except ImportError:
        # Older AstrBot or test environment without astrbot.api.web
        return 0

    def _ok(data: Any) -> Any:
        return json_response({"status": "ok", "data": data})

    def _err(exc: Exception) -> Any:
        if isinstance(exc, AdminApiError):
            return error_response(str(exc), status_code=exc.status_code)
        LOGGER.exception("AstrBot 插件 Web API 异常")
        return error_response(f"服务器内部错误：{str(exc)[:200]}", status_code=500)

    async def _read_body() -> dict[str, Any]:
        data = await web_request.json({})
        return data if isinstance(data, dict) else {}

    async def api_overview():
        try:
            return _ok(await service.get_overview())
        except Exception as exc:
            return _err(exc)

    async def api_refresh_league():
        try:
            return _ok(await service.refresh_league())
        except Exception as exc:
            return _err(exc)

    async def api_session():
        try:
            return _ok(await service.set_session(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_sessions():
        try:
            return _ok(await service.list_sessions())
        except Exception as exc:
            return _err(exc)

    async def api_sessions_delete():
        try:
            body = await _read_body()
            return _ok(await service.delete_user_session(str(body.get("user_key", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_sessions_remind():
        try:
            body = await _read_body()
            return _ok(await service.remind_user_session(str(body.get("user_key", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_targets():
        try:
            return _ok(await service.list_targets())
        except Exception as exc:
            return _err(exc)

    async def api_targets_upsert():
        try:
            return _ok(await service.upsert_target(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_targets_bulk():
        try:
            return _ok(await service.bulk_targets(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_targets_edit():
        try:
            body = await _read_body()
            return _ok(await service.edit_target(str(body.get("key", "")), body))
        except Exception as exc:
            return _err(exc)

    async def api_targets_delete():
        try:
            body = await _read_body()
            return _ok(await service.delete_target(str(body.get("key", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_targets_batch():
        try:
            return _ok(await service.batch_targets(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_targets_check():
        try:
            body = await _read_body()
            return _ok(await service.check_target(str(body.get("key", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_feed():
        try:
            q = web_request.query
            try:
                limit = int(q.get("limit", "60") or 60)
            except ValueError:
                limit = 60
            try:
                min_divine = float(q.get("min_divine", "0") or 0)
            except ValueError:
                min_divine = 0.0
            sniper_only_raw = str(q.get("sniper_only", "") or "").strip().casefold()
            sniper_only = sniper_only_raw in {"1", "true", "yes", "on"}
            return _ok(
                await service.get_feed(
                    group=str(q.get("group", "") or ""),
                    account=str(q.get("account", "") or ""),
                    rarity=str(q.get("rarity", "") or ""),
                    q=str(q.get("q", "") or ""),
                    currency=str(q.get("currency", "") or ""),
                    sort=str(q.get("sort", "time_desc") or "time_desc"),
                    min_divine=min_divine,
                    owner=str(q.get("owner", "") or ""),
                    sniper_only=sniper_only,
                    status=str(q.get("status", "") or ""),
                    slot=str(q.get("slot", "") or ""),
                    mod_mode=str(q.get("mod_mode", "and") or "and"),
                    mod_rules=str(q.get("mod_rules", "") or ""),
                    mod_exclude=str(q.get("mod_exclude", "") or ""),
                    limit=limit,
                )
            )
        except Exception as exc:
            return _err(exc)

    async def api_lookup():
        try:
            return _ok(await service.lookup_account(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_subscriptions():
        try:
            return _ok(await service.list_subscriptions())
        except Exception as exc:
            return _err(exc)

    async def api_subscriptions_edit():
        try:
            body = await _read_body()
            return _ok(await service.edit_subscription(str(body.get("umo", "")), body))
        except Exception as exc:
            return _err(exc)

    async def api_subscriptions_delete():
        try:
            body = await _read_body()
            return _ok(await service.delete_subscription(str(body.get("umo", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_subscriptions_test():
        try:
            body = await _read_body()
            return _ok(await service.test_subscription(str(body.get("umo", ""))))
        except Exception as exc:
            return _err(exc)

    async def api_sniper_get():
        try:
            return _ok(await service.get_sniper_keywords())
        except Exception as exc:
            return _err(exc)

    async def api_sniper_set():
        try:
            return _ok(await service.set_sniper_keywords(await _read_body()))
        except Exception as exc:
            return _err(exc)

    async def api_sold():
        try:
            q = web_request.query
            try:
                limit = int(q.get("limit", "80") or 80)
            except ValueError:
                limit = 80
            try:
                min_divine = float(q.get("min_divine", "0") or 0)
            except ValueError:
                min_divine = 0.0
            fast_only = str(q.get("fast_only", "") or "").strip().casefold() in {"1", "true", "yes", "on"}
            include_relisted = str(q.get("include_relisted", "") or "").strip().casefold() in {"1", "true", "yes", "on"}
            return _ok(
                await service.get_sold_feed(
                    group=str(q.get("group", "") or ""),
                    account=str(q.get("account", "") or ""),
                    q=str(q.get("q", "") or ""),
                    confidence=str(q.get("confidence", "") or ""),
                    fast_only=fast_only,
                    include_relisted=include_relisted,
                    min_divine=min_divine,
                    sort=str(q.get("sort", "sold_desc") or "sold_desc"),
                    slot=str(q.get("slot", "") or ""),
                    mod_mode=str(q.get("mod_mode", "and") or "and"),
                    mod_rules=str(q.get("mod_rules", "") or ""),
                    mod_exclude=str(q.get("mod_exclude", "") or ""),
                    limit=limit,
                )
            )
        except Exception as exc:
            return _err(exc)

    async def api_analytics():
        try:
            q = web_request.query
            try:
                top_n = int(q.get("top_n", "20") or 20)
            except ValueError:
                top_n = 20
            try:
                min_divine = float(q.get("min_divine", "0") or 0)
            except ValueError:
                min_divine = 0.0
            try:
                price_threshold = float(q.get("price_threshold", "1") or 1)
            except ValueError:
                price_threshold = 1.0
            craftable_raw = str(q.get("craftable_only", "1") or "1").strip().casefold()
            craftable_only = craftable_raw not in {"0", "false", "no", "off"}
            return _ok(
                await service.get_analytics(
                    group=str(q.get("group", "") or ""),
                    craftable_only=craftable_only,
                    min_divine=min_divine,
                    price_threshold=price_threshold,
                    top_n=top_n,
                )
            )
        except Exception as exc:
            return _err(exc)

    async def api_filters_get():
        try:
            return _ok(await service.get_saved_filters())
        except Exception as exc:
            return _err(exc)

    async def api_filters_save():
        try:
            return _ok(await service.save_filters(await _read_body()))
        except Exception as exc:
            return _err(exc)

    routes: list[tuple[str, Any, list[str], str]] = [
        (f"/{PLUGIN_NAME}/overview", api_overview, ["GET"], "PoE2 监控后台概览"),
        (f"/{PLUGIN_NAME}/refresh-league", api_refresh_league, ["POST"], "刷新 PoE2 当前赛季与汇率"),
        (f"/{PLUGIN_NAME}/session", api_session, ["POST"], "更新或清除运行时 POESESSID"),
        (f"/{PLUGIN_NAME}/sessions", api_sessions, ["GET"], "获取脱敏 POESESSID 会话池明细"),
        (f"/{PLUGIN_NAME}/sessions/delete", api_sessions_delete, ["POST"], "移除指定用户的 POESESSID"),
        (f"/{PLUGIN_NAME}/sessions/remind", api_sessions_remind, ["POST"], "私聊提醒指定用户更新 POESESSID"),
        (f"/{PLUGIN_NAME}/targets", api_targets, ["GET"], "获取监控主播名单"),
        (f"/{PLUGIN_NAME}/targets/upsert", api_targets_upsert, ["POST"], "添加或更新监控目标"),
        (f"/{PLUGIN_NAME}/targets/bulk", api_targets_bulk, ["POST"], "批量导入监控名单"),
        (f"/{PLUGIN_NAME}/targets/edit", api_targets_edit, ["POST"], "编辑监控目标"),
        (f"/{PLUGIN_NAME}/targets/delete", api_targets_delete, ["POST"], "删除监控目标"),
        (f"/{PLUGIN_NAME}/targets/batch", api_targets_batch, ["POST"], "批量操作多个监控目标"),
        (f"/{PLUGIN_NAME}/targets/check", api_targets_check, ["POST"], "手动拉取指定目标上架"),
        (f"/{PLUGIN_NAME}/feed", api_feed, ["GET"], "获取实时上架动态流"),
        (f"/{PLUGIN_NAME}/lookup", api_lookup, ["POST"], "网页版快捷商查"),
        (f"/{PLUGIN_NAME}/subscriptions", api_subscriptions, ["GET"], "获取 QQ 群订阅列表"),
        (f"/{PLUGIN_NAME}/subscriptions/edit", api_subscriptions_edit, ["POST"], "编辑 QQ 群订阅"),
        (f"/{PLUGIN_NAME}/subscriptions/delete", api_subscriptions_delete, ["POST"], "删除 QQ 群订阅"),
        (f"/{PLUGIN_NAME}/subscriptions/test", api_subscriptions_test, ["POST"], "测试 QQ 群推送"),
        (f"/{PLUGIN_NAME}/sniper", api_sniper_get, ["GET"], "获取关键词狙击列表"),
        (f"/{PLUGIN_NAME}/sniper/set", api_sniper_set, ["POST"], "保存关键词狙击列表"),
        (f"/{PLUGIN_NAME}/sold", api_sold, ["GET"], "获取疑似售出与爆款成交列表"),
        (f"/{PLUGIN_NAME}/analytics", api_analytics, ["GET"], "获取热销底材与做装选品分析"),
        (f"/{PLUGIN_NAME}/filters", api_filters_get, ["GET"], "获取已保存的筛选条件与方案"),
        (f"/{PLUGIN_NAME}/filters/save", api_filters_save, ["POST"], "保存或删除筛选条件与方案"),
    ]

    for route, handler, methods, desc in routes:
        register_fn(route, handler, methods, desc)
    LOGGER.info("已向 AstrBot 侧边栏面板注册 %d 个 Web API 路由。", len(routes))
    return len(routes)
