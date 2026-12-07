"""Embedded aiohttp Web Admin Dashboard server for astrbot_plugin_poe2_market_watch."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
import logging
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import unquote

from aiohttp import web

from .localization import canonical_currency, parse_price_threshold
from .models import (
    DEFAULT_GROUP,
    ChatSubscription,
    WatchTarget,
    clean_account_name,
    normalize_account_key,
    normalize_fetched_listing,
    parse_bulk_targets,
)
from .poe2_client import (
    TradeApiError,
    build_trade_search_url,
    region_label,
    server_http_base,
)

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.webui")

SESSION_COOKIE_NAME = "poe2_mw_session"
UI_HTML_PATH = Path(__file__).with_name("web_ui.html")


class MarketWatchWebServer:
    """Lightweight async Web Admin Dashboard hosted inside the AstrBot plugin."""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._signing_secret = secrets.token_bytes(32)
        self._bound_host = ""
        self._bound_port = 0
        self.last_start_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._runner is not None and self._site is not None

    @property
    def bound_url(self) -> str:
        if not self.is_running:
            return ""
        host = "127.0.0.1" if self._bound_host in {"0.0.0.0", "::", ""} else self._bound_host
        return f"http://{host}:{self._bound_port}"

    def _password(self) -> str:
        return str(self.plugin._get_config("webui_password", "") or "").strip()

    def _expected_cookie_token(self) -> str:
        pwd = self._password()
        if not pwd:
            return ""
        return hmac.new(
            self._signing_secret,
            pwd.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _is_authenticated(self, request: web.Request) -> bool:
        pwd = self._password()
        if not pwd:
            return True
        expected = self._expected_cookie_token()
        cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "")
        if cookie_val and hmac.compare_digest(cookie_val, expected):
            return True
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
            if token and (
                hmac.compare_digest(token, pwd)
                or hmac.compare_digest(token, expected)
            ):
                return True
        return False

    @web.middleware
    async def _auth_middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        path = request.path
        if path.startswith("/api/") and path not in {
            "/api/auth/status",
            "/api/login",
            "/api/logout",
        }:
            if not self._is_authenticated(request):
                return web.json_response(
                    {"ok": False, "error": "请先登录后台"},
                    status=401,
                )
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as exc:
            LOGGER.exception("Web 后台请求异常（%s %s）", request.method, path)
            return web.json_response(
                {"ok": False, "error": f"服务器内部错误：{str(exc)[:200]}"},
                status=500,
            )

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._auth_middleware])
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/auth/status", self.handle_auth_status)
        app.router.add_post("/api/login", self.handle_login)
        app.router.add_post("/api/logout", self.handle_logout)

        app.router.add_get("/api/overview", self.handle_overview)
        app.router.add_post("/api/refresh-league", self.handle_refresh_league)
        app.router.add_post("/api/session", self.handle_set_session)

        app.router.add_get("/api/targets", self.handle_list_targets)
        app.router.add_post("/api/targets", self.handle_upsert_target)
        app.router.add_post("/api/targets/bulk", self.handle_bulk_targets)
        app.router.add_patch("/api/targets/{key:.+}", self.handle_edit_target)
        app.router.add_delete("/api/targets/{key:.+}", self.handle_delete_target)
        app.router.add_post("/api/targets/{key:.+}/check", self.handle_check_target)

        app.router.add_get("/api/feed", self.handle_feed)
        app.router.add_post("/api/lookup", self.handle_lookup)

        app.router.add_get("/api/subscriptions", self.handle_list_subscriptions)
        app.router.add_patch("/api/subscriptions/{umo:.+}", self.handle_edit_subscription)
        app.router.add_delete("/api/subscriptions/{umo:.+}", self.handle_delete_subscription)
        app.router.add_post("/api/subscriptions/{umo:.+}/test", self.handle_test_subscription)
        return app

    async def start(self) -> None:
        if self.is_running:
            return
        enabled = self.plugin._get_config("webui_enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().casefold() in {"1", "true", "yes", "on", "是"}
        if not enabled:
            self.last_start_error = None
            return

        host = str(self.plugin._get_config("webui_host", "127.0.0.1") or "127.0.0.1").strip()
        try:
            port = int(self.plugin._get_config("webui_port", 8765) or 8765)
        except (TypeError, ValueError):
            port = 8765
        port = max(1024, min(65535, port))

        try:
            app = self.build_app()
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.TCPSite(runner, host=host, port=port)
            await site.start()
            self._runner = runner
            self._site = site
            self._bound_host = host
            self._bound_port = port
            self.last_start_error = None
            LOGGER.info("PoE2 市集监控 Web 后台已启动：http://%s:%d", host, port)
        except Exception as exc:
            self.last_start_error = f"启动 Web 后台失败（{host}:{port}）：{str(exc)[:180]}"
            LOGGER.warning("%s", self.last_start_error)
            await self.stop()

    async def stop(self) -> None:
        if self._runner is not None:
            try:
                await self._runner.cleanup()
            except Exception:
                pass
        self._runner = None
        self._site = None
        self._bound_host = ""
        self._bound_port = 0

    @staticmethod
    async def _read_json(request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    async def handle_index(self, _request: web.Request) -> web.Response:
        if not UI_HTML_PATH.is_file():
            return web.Response(text="web_ui.html missing", status=404)
        return web.Response(
            text=UI_HTML_PATH.read_text(encoding="utf-8"),
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_auth_status(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "auth_required": bool(self._password()),
                "authenticated": self._is_authenticated(request),
            }
        )

    async def handle_login(self, request: web.Request) -> web.Response:
        pwd = self._password()
        if not pwd:
            return web.json_response({"ok": True, "authenticated": True})
        body = await self._read_json(request)
        candidate = str(body.get("password", "") or "").strip()
        if not hmac.compare_digest(candidate, pwd):
            return web.json_response(
                {"ok": False, "error": "密码错误"},
                status=401,
            )
        resp = web.json_response({"ok": True, "authenticated": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            self._expected_cookie_token(),
            httponly=True,
            samesite="Lax",
            max_age=86400 * 7,
        )
        return resp

    async def handle_logout(self, _request: web.Request) -> web.Response:
        resp = web.json_response({"ok": True})
        resp.del_cookie(SESSION_COOKIE_NAME)
        return resp

    async def handle_overview(self, _request: web.Request) -> web.Response:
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
        live_enabled = engine._bool_cfg("live_search_enabled", True)
        live_max = engine._int_cfg("live_search_max_accounts", 10, 1, 18)
        poll_interval = engine._int_cfg("poll_interval_seconds", 180, 30, 3600)

        runtime_sid = bool(engine.runtime_session_id)
        cfg_sid = bool(engine.sanitize_session_id(engine._str_cfg("poe2_session_id", "")))
        has_session = runtime_sid or cfg_sid
        session_source = "runtime" if runtime_sid else ("config" if cfg_sid else "none")
        active_live = sorted(engine.active_live_keys)

        warnings: list[str] = []
        if not monitor_enabled:
            warnings.append("插件总开关 monitor_enabled 未开启（请在 AstrBot 插件设置中启用）")
        if region == "cn" and not has_session:
            warnings.append("国服市集必须配置有效的 POESESSID 才能拉取与监控")
        if enabled_count == 0:
            warnings.append("尚未添加任何监控目标")
        if not subs:
            warnings.append("尚未有任何 QQ 群/私聊订阅（请在目标 QQ 群发送 /市集订阅）")
        if has_session and engine.session_invalid:
            warnings.append("当前 POESESSID 已失效，请在系统页更新")

        return web.json_response(
            {
                "ok": True,
                "data": {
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
                    "session_source": session_source,
                    "session_invalid": engine.session_invalid,
                    "live_enabled": live_enabled,
                    "live_max_accounts": live_max,
                    "active_live_count": len(active_live),
                    "active_live_keys": active_live,
                    "live_error": engine.last_live_error,
                    "league_error": self.plugin._client.last_league_error,
                    "poll_interval_seconds": poll_interval,
                    "rate_limit_search": self.plugin._rate_limiter.status_summary("search"),
                    "rate_limit_fetch": self.plugin._rate_limiter.status_summary("fetch"),
                    "total_targets": len(targets),
                    "enabled_targets": enabled_count,
                    "total_subscriptions": len(subs),
                    "total_notified": total_notified,
                    "groups": groups,
                    "warnings": warnings,
                },
            }
        )

    async def handle_refresh_league(self, _request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        try:
            ctx = await self.plugin._engine.refresh_league(force=True)
            self.plugin._engine.trigger_reconcile()
            return web.json_response(
                {
                    "ok": True,
                    "league": ctx.league,
                    "region": ctx.region,
                    "rates": {
                        "divine_in_exalted": round(ctx.rates.divine_in_exalted, 2),
                        "divine_in_chaos": round(ctx.rates.divine_in_chaos, 2),
                    },
                }
            )
        except TradeApiError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=502)

    async def handle_set_session(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        body = await self._read_json(request)
        action = str(body.get("action", "set") or "set").strip().lower()
        if action == "clear":
            self.plugin._engine.set_runtime_session_id("")
            await self.plugin.put_kv_data("market_watch_runtime_session", "")
            self.plugin._engine.trigger_reconcile()
            return web.json_response({"ok": True, "message": "已清除运行时 POESESSID"})

        raw_sid = str(body.get("session_id", "") or "").strip()
        cleaned = self.plugin._engine.set_runtime_session_id(raw_sid)
        if not cleaned:
            return web.json_response(
                {"ok": False, "error": "POESESSID 格式无效"},
                status=400,
            )
        await self.plugin.put_kv_data("market_watch_runtime_session", cleaned)
        self.plugin._engine.trigger_reconcile()
        return web.json_response({"ok": True, "message": "已更新 POESESSID 并重新触发监听"})

    def _serialize_target(self, target: WatchTarget, active_live: set[str]) -> dict[str, Any]:
        league = target.league_name
        if ":" in league and league.split(":", 1)[0] in {"cn", "international"}:
            league = league.split(":", 1)[1]
        region = self.plugin._engine.configured_region()
        if target.recent_listings:
            region = str(target.recent_listings[0].get("region") or region)
        return {
            "key": target.key,
            "account": target.account,
            "alias": target.alias,
            "display_name": target.display_name,
            "group": target.group,
            "live": target.live,
            "active_live": target.key in active_live,
            "enabled": target.enabled,
            "min_price_amount": target.min_price_amount,
            "min_price_currency": target.min_price_currency,
            "baseline_ready": target.baseline_ready,
            "seen_count": len(target.seen_ids),
            "recent_count": len(target.recent_listings),
            "total_notified": target.total_notified,
            "last_checked_at": target.last_checked_at,
            "last_listing_at": target.last_listing_at,
            "last_error": target.last_error,
            "trade_url": build_trade_search_url(league, target.last_query_id, region=region),
        }

    async def handle_list_targets(self, _request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        active_live = self.plugin._engine.active_live_keys
        async with self.plugin._state_lock:
            items = [
                self._serialize_target(t, active_live)
                for t in sorted(
                    self.plugin._targets.values(),
                    key=lambda x: (x.group, (x.alias or x.account).casefold()),
                )
            ]
        return web.json_response({"ok": True, "data": items})

    async def handle_upsert_target(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        body = await self._read_json(request)
        account = clean_account_name(body.get("account", ""))
        if not account:
            return web.json_response({"ok": False, "error": "账号不能为空"}, status=400)

        alias = str(body.get("alias", "") or "").strip()[:40]
        group = str(body.get("group", DEFAULT_GROUP) or DEFAULT_GROUP).strip()[:32] or DEFAULT_GROUP
        live = bool(body.get("live", False))
        enabled = bool(body.get("enabled", True))
        try:
            min_amt = max(0.0, float(body.get("min_price_amount", 0.0) or 0.0))
        except (TypeError, ValueError):
            min_amt = 0.0
        min_cur = canonical_currency(str(body.get("min_price_currency", "divine")))
        if min_cur not in {"divine", "exalted", "chaos"}:
            min_cur = "divine"

        key = normalize_account_key(account)
        async with self.plugin._state_lock:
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
                )
                self.plugin._targets[key] = target
                saved_target = copy.deepcopy(target)
            ok = await self.plugin._save_state_locked()

        if not ok:
            return web.json_response({"ok": False, "error": "持久化保存失败"}, status=500)
        self.plugin._engine.trigger_reconcile()
        return web.json_response(
            {
                "ok": True,
                "data": self._serialize_target(
                    saved_target, self.plugin._engine.active_live_keys
                ),
            }
        )

    async def handle_bulk_targets(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        body = await self._read_json(request)
        text = str(body.get("text", "") or "")
        parsed = parse_bulk_targets(text, from_preset=False)
        if not parsed:
            return web.json_response(
                {"ok": False, "error": "未解析到有效的账号行"},
                status=400,
            )

        added = 0
        updated = 0
        async with self.plugin._state_lock:
            for item in parsed:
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
                    existed.enabled = True
                    existed.from_preset = False
                    updated += 1
            ok = await self.plugin._save_state_locked()

        if not ok:
            return web.json_response({"ok": False, "error": "批量保存失败"}, status=500)
        self.plugin._engine.trigger_reconcile()
        return web.json_response({"ok": True, "added": added, "updated": updated})

    async def handle_edit_target(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(unquote(request.match_info["key"]))
        body = await self._read_json(request)
        async with self.plugin._state_lock:
            target = self.plugin._targets.get(key)
            if target is None:
                return web.json_response({"ok": False, "error": "目标不存在"}, status=404)
            if "alias" in body:
                target.alias = str(body["alias"] or "").strip()[:40]
            if "group" in body:
                target.group = str(body["group"] or DEFAULT_GROUP).strip()[:32] or DEFAULT_GROUP
            if "live" in body:
                target.live = bool(body["live"])
            if "enabled" in body:
                target.enabled = bool(body["enabled"])
            if "min_price_amount" in body:
                try:
                    target.min_price_amount = max(0.0, float(body["min_price_amount"] or 0.0))
                except (TypeError, ValueError):
                    pass
            if "min_price_currency" in body:
                cur = canonical_currency(str(body["min_price_currency"]))
                if cur in {"divine", "exalted", "chaos"}:
                    target.min_price_currency = cur
            target.from_preset = False
            snapshot = copy.deepcopy(target)
            ok = await self.plugin._save_state_locked()

        if not ok:
            return web.json_response({"ok": False, "error": "保存失败"}, status=500)
        self.plugin._engine.trigger_reconcile()
        return web.json_response(
            {"ok": True, "data": self._serialize_target(snapshot, self.plugin._engine.active_live_keys)}
        )

    async def handle_delete_target(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(unquote(request.match_info["key"]))
        async with self.plugin._state_lock:
            removed = self.plugin._targets.pop(key, None)
            if removed is None:
                return web.json_response({"ok": False, "error": "目标不存在"}, status=404)
            for sub in self.plugin._subscriptions.values():
                if key in sub.accounts:
                    sub.accounts = [a for a in sub.accounts if a != key]
            ok = await self.plugin._save_state_locked()

        if not ok:
            return web.json_response({"ok": False, "error": "删除保存失败"}, status=500)
        self.plugin._engine.trigger_reconcile()
        return web.json_response({"ok": True})

    async def handle_check_target(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        key = normalize_account_key(unquote(request.match_info["key"]))
        async with self.plugin._state_lock:
            if key not in self.plugin._targets:
                return web.json_response({"ok": False, "error": "目标不存在"}, status=404)

        try:
            ctx = await self.plugin._engine.refresh_league()
            await self.plugin._engine.poll_target(key, ctx=ctx, refresh_recent=True)
        except TradeApiError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=502)

        async with self.plugin._state_lock:
            target = copy.deepcopy(self.plugin._targets.get(key))
        if target is None:
            return web.json_response({"ok": False, "error": "目标已被删除"}, status=404)
        return web.json_response(
            {
                "ok": not bool(target.last_error),
                "error": target.last_error,
                "target": self._serialize_target(target, self.plugin._engine.active_live_keys),
                "listings": target.recent_listings,
            }
        )

    async def handle_feed(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        group_filter = request.query.get("group", "").strip().casefold()
        account_filter = normalize_account_key(request.query.get("account", ""))
        rarity_filter = request.query.get("rarity", "").strip().casefold()
        search_q = request.query.get("q", "").strip().casefold()
        try:
            limit = max(1, min(200, int(request.query.get("limit", "60"))))
        except ValueError:
            limit = 60

        default_region = self.plugin._engine.configured_region()
        items: list[dict[str, Any]] = []
        async with self.plugin._state_lock:
            for target in self.plugin._targets.values():
                if group_filter and target.group.casefold() != group_filter:
                    continue
                if account_filter and target.key != account_filter:
                    continue
                for listing in target.recent_listings:
                    if rarity_filter and str(listing.get("rarity_zh", "")).casefold() != rarity_filter:
                        continue
                    if search_q:
                        haystack = " ".join(
                            [
                                str(listing.get("item_name", "")),
                                str(listing.get("account", "")),
                                str(target.alias),
                                " ".join(listing.get("mods") or []),
                            ]
                        ).casefold()
                        if search_q not in haystack:
                            continue
                    enriched = dict(listing)
                    enriched["target_key"] = target.key
                    enriched["display_seller"] = target.display_name
                    enriched["group"] = target.group
                    reg = str(enriched.get("region") or default_region)
                    lg = str(enriched.get("league") or target.league_name or "")
                    if ":" in lg and lg.split(":", 1)[0] in {"cn", "international"}:
                        lg = lg.split(":", 1)[1]
                    enriched["trade_url"] = build_trade_search_url(
                        lg, str(enriched.get("query_id") or target.last_query_id), region=reg
                    )
                    items.append(enriched)

        items.sort(key=lambda x: str(x.get("indexed") or ""), reverse=True)
        return web.json_response({"ok": True, "data": items[:limit], "total": len(items)})

    async def handle_lookup(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        body = await self._read_json(request)
        query = str(body.get("query", "") or "").strip()
        if not query:
            return web.json_response({"ok": False, "error": "请输入账号或别名"}, status=400)
        try:
            limit = max(1, min(10, int(body.get("limit", 6) or 6)))
        except (TypeError, ValueError):
            limit = 6

        async with self.plugin._state_lock:
            watched = self.plugin._find_target_locked(query)
            account_name = watched.account if watched is not None else clean_account_name(query)
            is_watched = watched is not None

        try:
            ctx = await self.plugin._engine.refresh_league()
            session_id = self.plugin._engine._active_session_id()
            query_id, item_ids, total = await self.plugin._client.search_account_listings(
                ctx.league, account_name, session_id=session_id
            )
        except TradeApiError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=502)

        if not item_ids:
            return web.json_response(
                {
                    "ok": True,
                    "account": account_name,
                    "is_watched": is_watched,
                    "league": ctx.league,
                    "region": ctx.region,
                    "total": 0,
                    "trade_url": build_trade_search_url(ctx.league, query_id, region=ctx.region),
                    "listings": [],
                }
            )

        try:
            raw_entries = await self.plugin._client.fetch_listings(
                query_id, item_ids[:limit], session_id=session_id, max_items=limit
            )
        except TradeApiError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=502)

        temp_target = WatchTarget(account=account_name, group="商查")
        max_mods = int(self.plugin._get_config("max_mods_per_item", 4) or 4)
        trade_url = build_trade_search_url(ctx.league, query_id, region=ctx.region)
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
                listings.append(norm)

        return web.json_response(
            {
                "ok": True,
                "account": account_name,
                "is_watched": is_watched,
                "league": ctx.league,
                "region": ctx.region,
                "total": total,
                "trade_url": trade_url,
                "listings": listings,
            }
        )

    async def handle_list_subscriptions(self, _request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        async with self.plugin._state_lock:
            subs = [s.to_dict() for s in sorted(self.plugin._subscriptions.values(), key=lambda x: x.umo)]
        return web.json_response({"ok": True, "data": subs})

    async def handle_edit_subscription(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        umo = unquote(request.match_info["umo"]).strip()
        body = await self._read_json(request)
        async with self.plugin._state_lock:
            sub = self.plugin._subscriptions.get(umo)
            if sub is None:
                return web.json_response({"ok": False, "error": "订阅会话不存在"}, status=404)
            if "subscribe_all" in body:
                sub.subscribe_all = bool(body["subscribe_all"])
            if "groups" in body and isinstance(body["groups"], list):
                sub.groups = sorted({str(g).strip() for g in body["groups"] if str(g).strip()})
            if "accounts" in body and isinstance(body["accounts"], list):
                sub.accounts = sorted(
                    {normalize_account_key(str(a)) for a in body["accounts"] if str(a).strip()}
                )
            if "threshold" in body:
                parsed = parse_price_threshold(str(body["threshold"]))
                if parsed is not None:
                    sub.min_price_amount, sub.min_price_currency = parsed
            else:
                if "min_price_amount" in body:
                    try:
                        sub.min_price_amount = max(0.0, float(body["min_price_amount"] or 0.0))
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
            return web.json_response({"ok": False, "error": "保存订阅失败"}, status=500)
        return web.json_response({"ok": True, "data": snapshot})

    async def handle_delete_subscription(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        umo = unquote(request.match_info["umo"]).strip()
        async with self.plugin._state_lock:
            removed = self.plugin._subscriptions.pop(umo, None)
            if removed is None:
                return web.json_response({"ok": False, "error": "订阅会话不存在"}, status=404)
            ok = await self.plugin._save_state_locked()
        if not ok:
            return web.json_response({"ok": False, "error": "删除失败"}, status=500)
        return web.json_response({"ok": True})

    async def handle_test_subscription(self, request: web.Request) -> web.Response:
        await self.plugin._ensure_state_loaded()
        umo = unquote(request.match_info["umo"]).strip()
        async with self.plugin._state_lock:
            if umo not in self.plugin._subscriptions:
                return web.json_response({"ok": False, "error": "订阅会话不存在"}, status=404)
        srv = region_label(self.plugin._engine.configured_region())
        ok = await self.plugin._send_notice_to_chat(
            umo,
            f"🔔 PoE2 主播市集监控（{srv}）后台测试推送成功！本会话推送通道正常。",
            [],
            None,
        )
        if not ok:
            return web.json_response({"ok": False, "error": "AstrBot 发送测试消息失败"}, status=502)
        return web.json_response({"ok": True})
