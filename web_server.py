"""Optional standalone aiohttp Web Admin server (mirrors AstrBot native Plugin View)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

from .admin_api import AdminApiError, MarketAdminService

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.webui")

SESSION_COOKIE_NAME = "poe2_mw_session"
UI_HTML_PATH = Path(__file__).parent / "views" / "dashboard" / "index.html"


class MarketWatchWebServer:
    """Optional standalone async HTTP server sharing the same UI & API as AstrBot sidebar."""

    def __init__(self, plugin: Any, service: MarketAdminService) -> None:
        self.plugin = plugin
        self.service = service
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
            "/api/plugin/page/bridge-sdk.js",
        }:
            if not self._is_authenticated(request):
                return web.json_response(
                    {"status": "error", "ok": False, "message": "请先登录后台", "error": "请先登录后台"},
                    status=401,
                )
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except AdminApiError as exc:
            return web.json_response(
                {"status": "error", "ok": False, "message": str(exc), "error": str(exc)},
                status=exc.status_code,
            )
        except Exception as exc:
            LOGGER.exception("Web 后台请求异常（%s %s）", request.method, path)
            msg = f"服务器内部错误：{str(exc)[:200]}"
            return web.json_response(
                {"status": "error", "ok": False, "message": msg, "error": msg},
                status=500,
            )

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._auth_middleware])
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/plugin/page/bridge-sdk.js", self.handle_bridge_stub)
        app.router.add_get("/api/auth/status", self.handle_auth_status)
        app.router.add_post("/api/login", self.handle_login)
        app.router.add_post("/api/logout", self.handle_logout)

        app.router.add_get("/api/overview", self.handle_overview)
        app.router.add_post("/api/refresh-league", self.handle_refresh_league)
        app.router.add_post("/api/session", self.handle_set_session)
        app.router.add_get("/api/sessions", self.handle_list_sessions)
        app.router.add_post("/api/sessions/delete", self.handle_delete_session)
        app.router.add_post("/api/sessions/remind", self.handle_remind_session)

        app.router.add_get("/api/targets", self.handle_list_targets)
        app.router.add_post("/api/targets/upsert", self.handle_upsert_target)
        app.router.add_post("/api/targets/bulk", self.handle_bulk_targets)
        app.router.add_post("/api/targets/edit", self.handle_edit_target)
        app.router.add_post("/api/targets/delete", self.handle_delete_target)
        app.router.add_post("/api/targets/batch", self.handle_batch_targets)
        app.router.add_post("/api/targets/check", self.handle_check_target)

        app.router.add_get("/api/feed", self.handle_feed)
        app.router.add_get("/api/sold", self.handle_sold)
        app.router.add_get("/api/analytics", self.handle_analytics)
        app.router.add_get("/api/filters", self.handle_get_filters)
        app.router.add_post("/api/filters/save", self.handle_save_filters)
        app.router.add_post("/api/lookup", self.handle_lookup)
        app.router.add_get("/api/sniper", self.handle_get_sniper)
        app.router.add_post("/api/sniper/set", self.handle_set_sniper)

        app.router.add_get("/api/subscriptions", self.handle_list_subscriptions)
        app.router.add_post("/api/subscriptions/edit", self.handle_edit_subscription)
        app.router.add_post("/api/subscriptions/delete", self.handle_delete_subscription)
        app.router.add_post("/api/subscriptions/test", self.handle_test_subscription)
        return app

    async def start(self) -> None:
        if self.is_running:
            return
        enabled = self.plugin._get_config("webui_enabled", False)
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
            LOGGER.info("PoE2 市集监控独立 Web 后台已启动：http://%s:%d", host, port)
        except Exception as exc:
            self.last_start_error = f"启动独立 Web 后台失败（{host}:{port}）：{str(exc)[:180]}"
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

    @staticmethod
    def _ok(data: Any) -> web.Response:
        return web.json_response({"status": "ok", "ok": True, "data": data})

    async def handle_index(self, _request: web.Request) -> web.Response:
        if not UI_HTML_PATH.is_file():
            return web.Response(text="views/dashboard/index.html missing", status=404)
        return web.Response(
            text=UI_HTML_PATH.read_text(encoding="utf-8"),
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_bridge_stub(self, _request: web.Request) -> web.Response:
        return web.Response(
            text="/* standalone mode */",
            content_type="application/javascript",
            charset="utf-8",
        )

    async def handle_auth_status(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "ok": True,
                "auth_required": bool(self._password()),
                "authenticated": self._is_authenticated(request),
            }
        )

    async def handle_login(self, request: web.Request) -> web.Response:
        pwd = self._password()
        if not pwd:
            return web.json_response({"status": "ok", "ok": True, "authenticated": True})
        body = await self._read_json(request)
        candidate = str(body.get("password", "") or "").strip()
        if not hmac.compare_digest(candidate, pwd):
            return web.json_response(
                {"status": "error", "ok": False, "message": "密码错误", "error": "密码错误"},
                status=401,
            )
        resp = web.json_response({"status": "ok", "ok": True, "authenticated": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            self._expected_cookie_token(),
            httponly=True,
            samesite="Lax",
            max_age=86400 * 7,
        )
        return resp

    async def handle_logout(self, _request: web.Request) -> web.Response:
        resp = web.json_response({"status": "ok", "ok": True})
        resp.del_cookie(SESSION_COOKIE_NAME)
        return resp

    async def handle_overview(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.get_overview())

    async def handle_refresh_league(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.refresh_league())

    async def handle_set_session(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.set_session(await self._read_json(request)))

    async def handle_list_sessions(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.list_sessions())

    async def handle_delete_session(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.delete_user_session(str(body.get("user_key", ""))))

    async def handle_remind_session(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.remind_user_session(str(body.get("user_key", ""))))

    async def handle_list_targets(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.list_targets())

    async def handle_upsert_target(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.upsert_target(await self._read_json(request)))

    async def handle_bulk_targets(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.bulk_targets(await self._read_json(request)))

    async def handle_edit_target(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.edit_target(str(body.get("key", "")), body))

    async def handle_delete_target(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.delete_target(str(body.get("key", ""))))

    async def handle_batch_targets(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.batch_targets(await self._read_json(request)))

    async def handle_check_target(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.check_target(str(body.get("key", ""))))

    async def handle_feed(self, request: web.Request) -> web.Response:
        try:
            limit = int(request.query.get("limit", "60") or 60)
        except ValueError:
            limit = 60
        try:
            min_divine = float(request.query.get("min_divine", "0") or 0)
        except ValueError:
            min_divine = 0.0
        sniper_only = str(request.query.get("sniper_only", "") or "").strip().casefold() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return self._ok(
            await self.service.get_feed(
                group=request.query.get("group", ""),
                account=request.query.get("account", ""),
                rarity=request.query.get("rarity", ""),
                q=request.query.get("q", ""),
                currency=request.query.get("currency", ""),
                sort=request.query.get("sort", "time_desc"),
                min_divine=min_divine,
                owner=request.query.get("owner", ""),
                sniper_only=sniper_only,
                status=request.query.get("status", ""),
                slot=request.query.get("slot", ""),
                mod_mode=request.query.get("mod_mode", "and"),
                mod_rules=request.query.get("mod_rules", ""),
                mod_exclude=request.query.get("mod_exclude", ""),
                limit=limit,
            )
        )

    async def handle_sold(self, request: web.Request) -> web.Response:
        try:
            limit = int(request.query.get("limit", "80") or 80)
        except ValueError:
            limit = 80
        try:
            min_divine = float(request.query.get("min_divine", "0") or 0)
        except ValueError:
            min_divine = 0.0
        fast_only = str(request.query.get("fast_only", "") or "").strip().casefold() in {
            "1",
            "true",
            "yes",
            "on",
        }
        include_relisted = str(
            request.query.get("include_relisted", "") or ""
        ).strip().casefold() in {"1", "true", "yes", "on"}
        return self._ok(
            await self.service.get_sold_feed(
                group=request.query.get("group", ""),
                account=request.query.get("account", ""),
                q=request.query.get("q", ""),
                confidence=request.query.get("confidence", ""),
                fast_only=fast_only,
                include_relisted=include_relisted,
                min_divine=min_divine,
                sort=request.query.get("sort", "sold_desc"),
                slot=request.query.get("slot", ""),
                mod_mode=request.query.get("mod_mode", "and"),
                mod_rules=request.query.get("mod_rules", ""),
                mod_exclude=request.query.get("mod_exclude", ""),
                limit=limit,
            )
        )

    async def handle_analytics(self, request: web.Request) -> web.Response:
        try:
            top_n = int(request.query.get("top_n", "20") or 20)
        except ValueError:
            top_n = 20
        try:
            min_divine = float(request.query.get("min_divine", "0") or 0)
        except ValueError:
            min_divine = 0.0
        try:
            price_threshold = float(request.query.get("price_threshold", "1") or 1)
        except ValueError:
            price_threshold = 1.0
        craftable_raw = str(request.query.get("craftable_only", "1") or "1").strip().casefold()
        craftable_only = craftable_raw not in {"0", "false", "no", "off"}
        return self._ok(
            await self.service.get_analytics(
                group=request.query.get("group", ""),
                craftable_only=craftable_only,
                min_divine=min_divine,
                price_threshold=price_threshold,
                top_n=top_n,
            )
        )

    async def handle_get_filters(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.get_saved_filters())

    async def handle_save_filters(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.save_filters(await self._read_json(request)))

    async def handle_get_sniper(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.get_sniper_keywords())

    async def handle_set_sniper(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.set_sniper_keywords(await self._read_json(request)))

    async def handle_lookup(self, request: web.Request) -> web.Response:
        return self._ok(await self.service.lookup_account(await self._read_json(request)))

    async def handle_list_subscriptions(self, _request: web.Request) -> web.Response:
        return self._ok(await self.service.list_subscriptions())

    async def handle_edit_subscription(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(
            await self.service.edit_subscription(str(body.get("umo", "")), body)
        )

    async def handle_delete_subscription(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.delete_subscription(str(body.get("umo", ""))))

    async def handle_test_subscription(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        return self._ok(await self.service.test_subscription(str(body.get("umo", ""))))
