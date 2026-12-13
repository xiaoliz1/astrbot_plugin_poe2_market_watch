"""Unit and integration tests for astrbot_plugin_poe2_market_watch."""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from typing import Any

# Ensure plugin parent directory is importable as a package.
PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR.parent))


def _install_optional_stubs() -> None:
    """Stub aiohttp and astrbot when running tests outside AstrBot runtime."""
    if "aiohttp" not in sys.modules:
        aiohttp_mod = types.ModuleType("aiohttp")

        class _WSMsgType:
            TEXT = 1
            CLOSED = 2
            CLOSING = 3
            ERROR = 4

        class _WSServerHandshakeError(Exception):
            def __init__(self, status: int = 403) -> None:
                super().__init__(f"WS {status}")
                self.status = status

        class _ClientTimeout:
            def __init__(self, total: float = 30) -> None:
                self.total = total

        class _ClientSession:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                self.closed = False

            async def close(self) -> None:
                self.closed = True

        aiohttp_mod.WSMsgType = _WSMsgType
        aiohttp_mod.WSServerHandshakeError = _WSServerHandshakeError
        aiohttp_mod.ClientTimeout = _ClientTimeout
        aiohttp_mod.ClientSession = _ClientSession

        web_mod = types.ModuleType("aiohttp.web")

        class _HTTPException(Exception):
            pass

        class _Response:
            def __init__(
                self,
                *,
                text: str = "",
                status: int = 200,
                content_type: str = "text/plain",
                charset: str = "utf-8",
                json_data: Any = None,
            ) -> None:
                self.text = text
                self.status = status
                self.content_type = content_type
                self.charset = charset
                self.json_data = json_data
                self.cookies: dict[str, str] = {}

            def set_cookie(self, name: str, value: str, **_kwargs: Any) -> None:
                self.cookies[name] = value

            def del_cookie(self, name: str) -> None:
                self.cookies.pop(name, None)

        class _Router:
            def __init__(self) -> None:
                self.routes: list[tuple[str, str, Any]] = []

            def add_get(self, path: str, handler: Any) -> None:
                self.routes.append(("GET", path, handler))

            def add_post(self, path: str, handler: Any) -> None:
                self.routes.append(("POST", path, handler))

            def add_patch(self, path: str, handler: Any) -> None:
                self.routes.append(("PATCH", path, handler))

            def add_delete(self, path: str, handler: Any) -> None:
                self.routes.append(("DELETE", path, handler))

        class _Application:
            def __init__(self, middlewares: list[Any] | None = None) -> None:
                self.middlewares = middlewares or []
                self.router = _Router()

        class _AppRunner:
            def __init__(self, app: Any, **_kwargs: Any) -> None:
                self.app = app

            async def setup(self) -> None:
                pass

            async def cleanup(self) -> None:
                pass

        class _TCPSite:
            def __init__(self, runner: Any, host: str = "127.0.0.1", port: int = 8765) -> None:
                self.runner = runner
                self.host = host
                self.port = port

            async def start(self) -> None:
                pass

        def _json_response(data: Any, status: int = 200) -> _Response:
            return _Response(
                status=status,
                content_type="application/json",
                json_data=data,
            )

        def _middleware(fn: Any) -> Any:
            return fn

        web_mod.HTTPException = _HTTPException
        web_mod.Response = _Response
        web_mod.StreamResponse = _Response
        web_mod.Request = object
        web_mod.Application = _Application
        web_mod.AppRunner = _AppRunner
        web_mod.TCPSite = _TCPSite
        web_mod.json_response = _json_response
        web_mod.middleware = _middleware
        aiohttp_mod.web = web_mod

        sys.modules["aiohttp"] = aiohttp_mod
        sys.modules["aiohttp.web"] = web_mod

    if "astrbot" not in sys.modules:
        astrbot = types.ModuleType("astrbot")
        api = types.ModuleType("astrbot.api")
        event_mod = types.ModuleType("astrbot.api.event")
        comp_mod = types.ModuleType("astrbot.api.message_components")
        star_mod = types.ModuleType("astrbot.api.star")

        class AstrBotConfig(dict):
            pass

        class Plain:
            def __init__(self, text: str) -> None:
                self.text = text

        class Image:
            def __init__(self, source: Any) -> None:
                self.source = source

            @classmethod
            def fromURL(cls, url: str) -> "Image":
                return cls(url)

            @classmethod
            def fromBytes(cls, data: bytes) -> "Image":
                return cls(data)

            @classmethod
            def fromBase64(cls, b64: str) -> "Image":
                return cls(b64)

        class MessageChain:
            def __init__(self, chain: list[Any]) -> None:
                self.chain = chain

        class AstrMessageEvent:
            def __init__(
                self,
                message: str,
                umo: str = "qq:GroupMessage:10001",
                is_admin: bool = True,
                is_private: bool = False,
                platform_id: str = "qq",
                sender_id: str = "100001",
                sender_name: str = "测试群友",
            ) -> None:
                self._message = message
                self.unified_msg_origin = umo
                self._is_admin = is_admin
                self._is_private = is_private
                self._platform_id = platform_id
                self._sender_id = sender_id
                self._sender_name = sender_name

            def get_message_str(self) -> str:
                return self._message

            def is_admin(self) -> bool:
                return self._is_admin

            def is_private_chat(self) -> bool:
                return self._is_private

            def get_platform_id(self) -> str:
                return self._platform_id

            def get_sender_id(self) -> str:
                return self._sender_id

            def get_sender_name(self) -> str:
                return self._sender_name

            def plain_result(self, text: str) -> str:
                return text

            def chain_result(self, chain: list[Any]) -> MessageChain:
                return MessageChain(chain)

        class _Filter:
            @staticmethod
            def command(_name: str):
                def decorator(fn):
                    return fn

                return decorator

        class Context:
            def __init__(self) -> None:
                self.sent: list[tuple[str, MessageChain]] = []
                self.registered_web_apis: list[tuple[str, Any, list[str], str]] = []

            async def send_message(self, umo: str, chain: MessageChain) -> bool:
                self.sent.append((umo, chain))
                return True

            def register_web_api(
                self, route: str, handler: Any, methods: list[str], desc: str
            ) -> None:
                self.registered_web_apis.append((route, handler, methods, desc))

        web_api_mod = types.ModuleType("astrbot.api.web")

        class _StubWebRequest:
            def __init__(self) -> None:
                self._json: dict[str, Any] = {}
                self.query: dict[str, str] = {}

            async def json(self, default: Any = None) -> Any:
                return self._json if self._json is not None else default

        _stub_web_request = _StubWebRequest()

        def _json_response(data: Any = None, *, status_code: int = 200, **_kwargs: Any) -> dict[str, Any]:
            return {"status_code": status_code, "body": data}

        def _error_response(message: str, *, status_code: int = 400, data: Any = None, **_kwargs: Any) -> dict[str, Any]:
            return {
                "status_code": status_code,
                "body": {"status": "error", "message": message, "data": data},
            }

        web_api_mod.request = _stub_web_request
        web_api_mod.json_response = _json_response
        web_api_mod.error_response = _error_response

        class Star:
            def __init__(self, context: Context) -> None:
                self.context = context
                self._kv: dict[str, Any] = {}

            async def get_kv_data(self, key: str, default: Any = None) -> Any:
                return self._kv.get(key, default)

            async def put_kv_data(self, key: str, value: Any) -> None:
                self._kv[key] = value

        def register(*_args: Any, **_kwargs: Any):
            def decorator(cls):
                return cls

            return decorator

        api.AstrBotConfig = AstrBotConfig
        event_mod.AstrMessageEvent = AstrMessageEvent
        event_mod.MessageChain = MessageChain
        event_mod.filter = _Filter
        comp_mod.Plain = Plain
        comp_mod.Image = Image
        star_mod.Context = Context
        star_mod.Star = Star
        star_mod.register = register

        sys.modules["astrbot"] = astrbot
        sys.modules["astrbot.api"] = api
        sys.modules["astrbot.api.event"] = event_mod
        sys.modules["astrbot.api.message_components"] = comp_mod
        sys.modules["astrbot.api.star"] = star_mod
        sys.modules["astrbot.api.web"] = web_api_mod


_install_optional_stubs()

from astrbot.api import AstrBotConfig  # noqa: E402
from astrbot.api.event import AstrMessageEvent  # noqa: E402
from astrbot.api.star import Context  # noqa: E402

from astrbot_plugin_poe2_market_watch.card_renderer import (  # noqa: E402
    render_market_card_png,
)
from astrbot_plugin_poe2_market_watch.formatter import (  # noqa: E402
    format_listing_notification,
    format_target_list,
)
from astrbot_plugin_poe2_market_watch.localization import (  # noqa: E402
    ExchangeRates,
    clean_poe2_mod_text,
    currency_name_zh,
    extract_item_mods,
    localize_item_display_name,
    parse_price_threshold,
)
from astrbot_plugin_poe2_market_watch.main import Poe2MarketWatchPlugin  # noqa: E402
from astrbot_plugin_poe2_market_watch.models import (  # noqa: E402
    ChatSubscription,
    WatchTarget,
    listing_meets_threshold,
    normalize_fetched_listing,
    parse_bulk_targets,
    parse_target_line,
)
from astrbot_plugin_poe2_market_watch.monitor import MarketMonitorEngine  # noqa: E402
from astrbot_plugin_poe2_market_watch.poe2_client import (  # noqa: E402
    LeagueContext,
    SessionAuthError,
    build_account_search_payload,
    build_trade_search_url,
)
from astrbot_plugin_poe2_market_watch.rate_limiter import (  # noqa: E402
    TradeRateLimiter,
    parse_rate_limit_header,
)


def _sample_fetch_entry(
    listing_id: str,
    *,
    account: str = "Fubgun#1234",
    name: str = "Glyph Span",
    type_line: str = "Drakeskin Boots",
    rarity: str = "Rare",
    amount: float = 5,
    currency: str = "divine",
    indexed: str = "2026-12-07T05:37:02Z",
) -> dict[str, Any]:
    return {
        "id": listing_id,
        "listing": {
            "method": "psapi",
            "indexed": indexed,
            "price": {"type": "~b/o", "amount": amount, "currency": currency},
            "fee": 12000,
            "account": {"name": account, "lastCharacterName": "FubZoom"},
        },
        "item": {
            "id": listing_id,
            "name": name,
            "typeLine": type_line,
            "baseType": type_line,
            "rarity": rarity,
            "ilvl": 83,
            "corrupted": True,
            "icon": "https://web.poecdn.com/gen/image/sample.png",
            "explicitMods": [
                {
                    "description": "35% increased Movement Speed",
                    "domain": "explicit",
                    "hash": "stat.explicit.stat_2250533757",
                    "mods": [{"tier": "P1", "level": 82}],
                },
                {
                    "description": "+38% to [Resistances|Cold Resistance]",
                    "domain": "explicit",
                    "hash": "stat.explicit.stat_4220027924",
                    "mods": [{"tier": "S2", "level": 71}],
                },
                {
                    "description": "58% increased [Evasion] and [EnergyShield|Energy Shield]",
                    "flags": {"desecrated": True},
                    "mods": [{"tier": "P4", "level": 46}],
                },
            ],
        },
    }


class RateLimiterTests(unittest.TestCase):
    def test_parse_ggg_headers_and_compute_wait(self) -> None:
        specs = parse_rate_limit_header("5:10:60,15:60:300,30:300:1800")
        self.assertEqual(len(specs), 3)
        self.assertEqual(specs[2], (30, 300.0, 1800.0))

        limiter = TradeRateLimiter(safety_margin_seconds=1.0)
        backoff = limiter.update_from_headers(
            "search",
            {
                "X-Rate-Limit-Rules": "ip",
                "X-Rate-Limit-Ip": "5:10:60,30:300:1800",
                "X-Rate-Limit-Ip-State": "4:10:0,28:300:0",
            },
            status_code=200,
            now=1000.0,
        )
        self.assertEqual(backoff, 0.0)
        # At 4/4 effective hits on 10s window -> must wait!
        wait = limiter.compute_wait_seconds("search", now=1001.0)
        self.assertGreater(wait, 0.0)

    def test_retry_after_and_penalty_enforced(self) -> None:
        limiter = TradeRateLimiter(safety_margin_seconds=1.0)
        backoff = limiter.update_from_headers(
            "search",
            {
                "X-Rate-Limit-Ip": "5:10:60",
                "X-Rate-Limit-Ip-State": "6:10:60",
                "Retry-After": "45",
            },
            status_code=429,
            now=500.0,
        )
        self.assertGreaterEqual(backoff, 61.0)
        wait = limiter.compute_wait_seconds("search", now=510.0)
        self.assertGreaterEqual(wait, 50.0)


class LocalizationAndModelsTests(unittest.TestCase):
    def test_currency_and_item_localization_simplified_chinese(self) -> None:
        self.assertEqual(currency_name_zh("divine"), "神圣石")
        self.assertEqual(currency_name_zh("exalted"), "崇高石")
        self.assertEqual(currency_name_zh("chaos"), "混沌石")
        self.assertEqual(currency_name_zh("some-new-orb"), "some-new-orb")

        # Unique item -> pure Simplified Chinese
        hh = localize_item_display_name(
            {"name": "Headhunter", "typeLine": "Heavy Belt", "baseType": "Heavy Belt"}
        )
        self.assertEqual(hh, "猎首 · 重革腰带")

        # Magic items -> translate clean baseType instead of English affix typeLine
        staff = localize_item_display_name(
            {
                "name": "",
                "typeLine": "Professor's Pyrophyte Staff of Legerdemain",
                "baseType": "Pyrophyte Staff",
            }
        )
        self.assertEqual(staff, "耐火长杖")

        robe = localize_item_display_name(
            {
                "name": "",
                "typeLine": "Rapturous Sacramental Robe of the Ice",
                "baseType": "Sacramental Robe",
            }
        )
        self.assertEqual(robe, "圣礼束衣")

        # Rare item -> Simplified Chinese baseType
        rare = localize_item_display_name(
            {"name": "Glyph Span", "typeLine": "Drakeskin Boots", "baseType": "Drakeskin Boots"}
        )
        self.assertEqual(rare, "龙皮长靴")

        # Waystone & Uncut Gem patterns
        waystone = localize_item_display_name(
            {"name": "", "typeLine": "Waystone (Tier 6)", "baseType": "Waystone (Tier 6)"}
        )
        self.assertEqual(waystone, "引路石 (T6)")

        uncut = localize_item_display_name(
            {"name": "", "typeLine": "Uncut Skill Gem (Level 18)", "baseType": "Uncut Skill Gem (Level 18)"}
        )
        self.assertEqual(uncut, "未切割技能宝石 (Lv.18)")

        # Unmapped item -> preserve English fallback
        unknown = localize_item_display_name(
            {"name": "", "typeLine": "Mystery Unreleased Base", "baseType": "Mystery Unreleased Base"}
        )
        self.assertEqual(unknown, "Mystery Unreleased Base")

    def test_poe2_mod_extraction_translates_to_simplified_chinese(self) -> None:
        self.assertEqual(
            clean_poe2_mod_text("+38% to [Resistances|Cold Resistance] and [Evasion]"),
            "+38% to Cold Resistance and Evasion",
        )
        entry = _sample_fetch_entry("id1")
        mods = extract_item_mods(entry["item"], max_mods=4)
        self.assertEqual(len(mods), 3)
        self.assertEqual(mods[0], "[P1] 移动速度提高 35%")
        self.assertEqual(mods[1], "[S2] 冰霜抗性 +38%")
        # Without hash -> falls back cleanly to bracket-stripped description
        self.assertEqual(mods[2], "[亵渎] [P4] 58% increased Evasion and Energy Shield")

        # Verify exact screenshot mods from 锦鲤#2050
        screenshot_item = {
            "implicitMods": [
                {
                    "description": "23% increased [ESRechargeRate|Energy Shield Recharge Rate]",
                    "domain": "implicit",
                    "hash": "stat.implicit.stat_2339757871",
                }
            ],
            "explicitMods": [
                {
                    "description": "+196 to maximum Life",
                    "domain": "explicit",
                    "hash": "stat.explicit.stat_3299347043",
                    "mods": [{"tier": "P2"}],
                },
                {
                    "description": "113% increased [Spell] Damage",
                    "domain": "explicit",
                    "hash": "stat.explicit.stat_2974417149",
                    "mods": [{"tier": "P5"}],
                },
                {
                    "description": "43% increased Cast Speed",
                    "domain": "explicit",
                    "hash": "stat.explicit.stat_2891184298",
                    "mods": [{"tier": "S3"}],
                },
            ],
        }
        zh_mods = extract_item_mods(screenshot_item, max_mods=4)
        self.assertEqual(
            zh_mods,
            [
                "[基底] 能量护盾充能率提高 23%",
                "[P2] +196 生命上限",
                "[P5] 法术伤害提高 113%",
                "[S3] 施法速度提高 43%",
            ],
        )

    def test_price_threshold_parsing_and_conversion(self) -> None:
        self.assertEqual(parse_price_threshold("1.5d"), (1.5, "divine"))
        self.assertEqual(parse_price_threshold("50e"), (50.0, "exalted"))
        self.assertEqual(parse_price_threshold("20混沌"), (20.0, "chaos"))
        self.assertEqual(parse_price_threshold("0"), (0.0, "divine"))

        rates = ExchangeRates(divine_in_exalted=400.0, divine_in_chaos=10.0)
        target = WatchTarget(account="Fubgun#1234", alias="Fubgun", group="热门主播")
        cheap = normalize_fetched_listing(
            _sample_fetch_entry("cheap1", amount=100, currency="exalted"),
            target=target,
            league="Forbidden Rites",
            query_id="q1",
            rates=rates,
        )
        expensive = normalize_fetched_listing(
            _sample_fetch_entry("exp1", amount=600, currency="exalted"),
            target=target,
            league="Forbidden Rites",
            query_id="q1",
            rates=rates,
        )
        assert cheap is not None and expensive is not None
        self.assertFalse(listing_meets_threshold(cheap, 1.0, "divine", rates))
        self.assertTrue(listing_meets_threshold(expensive, 1.0, "divine", rates))
        self.assertTrue(listing_meets_threshold(cheap, 50.0, "exalted", rates))

    def test_bulk_target_parsing(self) -> None:
        raw = """
        # comment line
        Fubgun#1234 | Fubgun | 热门主播 | 2d | live
        Ruetoo#5678, 猫哥, 热门主播, 50e
        Ben#9999 Ben 竞速大佬
        """
        targets = parse_bulk_targets(raw)
        self.assertEqual(len(targets), 3)
        by_key = {t.key: t for t in targets}
        self.assertTrue(by_key["fubgun#1234"].live)
        self.assertEqual(by_key["fubgun#1234"].alias, "Fubgun")
        self.assertEqual(by_key["fubgun#1234"].group, "热门主播")
        self.assertEqual(by_key["fubgun#1234"].min_price_amount, 2.0)
        self.assertEqual(by_key["ruetoo#5678"].min_price_amount, 50.0)
        self.assertEqual(by_key["ruetoo#5678"].min_price_currency, "exalted")
        self.assertEqual(by_key["ben#9999"].group, "竞速大佬")


class FakeTradeClient:
    """In-memory fake PoE2 Trade2 client for deterministic monitor tests."""

    def __init__(self) -> None:
        self.search_results: dict[str, tuple[str, list[str]]] = {}
        self.fetch_db: dict[str, dict[str, Any]] = {}
        self.live_batches: list[list[str]] = []
        self.raise_ws_auth = False
        self.last_league_error: str | None = None
        self.used_session_ids: list[str] = []
        self.invalid_sessions: set[str] = set()

    def update_network_config(
        self, user_agent: str, proxy_url: str, region: str | None = None
    ) -> None:
        self.region = region or getattr(self, "region", "international")

    async def close(self) -> None:
        pass

    async def resolve_league_context(
        self,
        league_override: str = "",
        force_refresh: bool = False,
        cn_divine_exalted_rate: float = 0.0,
    ) -> LeagueContext:
        region = getattr(self, "region", "international")
        default_league = "周年庆巅峰挑战" if region == "cn" else "Forbidden Rites"
        return LeagueContext(
            league=league_override or default_league,
            rates=ExchangeRates(
                divine_in_exalted=cn_divine_exalted_rate if region == "cn" else 400.0,
                divine_in_chaos=0.0 if region == "cn" else 10.0,
            ),
            region=region,
        )

    async def search_account_listings(
        self, league: str, account_name: str, **kwargs: Any
    ) -> tuple[str, list[str], int]:
        sid = str(kwargs.get("session_id", "") or "")
        self.used_session_ids.append(sid)
        if sid and sid in self.invalid_sessions:
            raise SessionAuthError("POESESSID expired (401)", status_code=401)
        qid, ids = self.search_results.get(account_name.casefold(), ("q_empty", []))
        return qid, list(ids), len(ids)

    async def fetch_listings(
        self, query_id: str, item_ids: list[str], **_kwargs: Any
    ) -> list[dict[str, Any]]:
        return [self.fetch_db[i] for i in item_ids if i in self.fetch_db]

    async def stream_live_ids(
        self, league: str, query_id: str, session_id: str, *, on_connected: Any = None
    ):
        if self.raise_ws_auth:
            raise SessionAuthError("401", status_code=401)
        if callable(on_connected):
            on_connected()
        for batch in self.live_batches:
            yield batch


class MonitorEngineAndPluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_baseline_then_new_listing_and_price_filtering(self) -> None:
        client = FakeTradeClient()
        old_item = _sample_fetch_entry("old_1", amount=10, currency="divine")
        cheap_new = _sample_fetch_entry("new_cheap", amount=20, currency="exalted")
        big_new = _sample_fetch_entry(
            "new_big",
            name="Headhunter",
            type_line="Heavy Belt",
            rarity="Unique",
            amount=80,
            currency="divine",
        )
        client.fetch_db = {
            "old_1": old_item,
            "new_cheap": cheap_new,
            "new_big": big_new,
        }
        client.search_results["fubgun#1234"] = ("q_fub", ["old_1"])

        target = WatchTarget(account="Fubgun#1234", alias="Fubgun", group="热门主播")
        targets = {target.key: target}
        subs = {
            "qq:GroupMessage:111": ChatSubscription(
                umo="qq:GroupMessage:111",
                subscribe_all=True,
                min_price_amount=0.0,
            ),
            "qq:GroupMessage:222": ChatSubscription(
                umo="qq:GroupMessage:222",
                subscribe_all=False,
                groups=["热门主播"],
                min_price_amount=1.0,
                min_price_currency="divine",
            ),
            "qq:GroupMessage:333": ChatSubscription(
                umo="qq:GroupMessage:333",
                subscribe_all=False,
                groups=["其他分组"],
            ),
        }

        sent_messages: list[tuple[str, str, list[str], bytes | None]] = []

        async def fake_send(
            umo: str,
            text: str,
            images: list[str],
            card_png: bytes | None = None,
            fallback_text: str = "",
        ) -> bool:
            sent_messages.append((umo, text, images, card_png))
            return True

        async def fake_persist() -> bool:
            return True

        cfg = {
            "monitor_enabled": True,
            "poe2_session_id": "test_poll_sid_1",
            "show_item_mods": True,
            "max_mods_per_item": 4,
            "max_details_per_notice": 4,
            "send_item_images": True,
            "card_image_enabled": False,
        }
        engine = MarketMonitorEngine(
            client=client,  # type: ignore[arg-type]
            get_config=lambda k, d=None: cfg.get(k, d),
            send_notice=fake_send,
            persist_state=fake_persist,
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions=subs,
        )

        # 1st poll: baseline only -> ZERO QQ notifications!
        await engine.poll_target(target.key)
        self.assertTrue(target.baseline_ready)
        self.assertEqual(len(sent_messages), 0)
        self.assertEqual(len(target.recent_listings), 1)

        # 2nd poll: two new items appear (one cheap 20e, one expensive 80d)
        client.search_results["fubgun#1234"] = (
            "q_fub2",
            ["new_big", "new_cheap", "old_1"],
        )
        await engine.poll_target(target.key)

        by_umo = {umo: (text, imgs, png) for umo, text, imgs, png in sent_messages}
        # Group 111 (no price filter) receives BOTH items.
        self.assertIn("qq:GroupMessage:111", by_umo)
        self.assertIn("新上架 2 件物品", by_umo["qq:GroupMessage:111"][0])
        self.assertIn("猎首", by_umo["qq:GroupMessage:111"][0])
        self.assertIn("市集直达：https://www.pathofexile.com/trade2/search/poe2/Forbidden%20Rites/q_fub2", by_umo["qq:GroupMessage:111"][0])
        self.assertEqual(len(by_umo["qq:GroupMessage:111"][1]), 2)
        self.assertIsNone(by_umo["qq:GroupMessage:111"][2])

        # Group 222 (>= 1 divine) receives ONLY Headhunter (80d), NOT 20e boots!
        self.assertIn("qq:GroupMessage:222", by_umo)
        self.assertIn("新上架 1 件物品", by_umo["qq:GroupMessage:222"][0])
        self.assertIn("猎首", by_umo["qq:GroupMessage:222"][0])
        self.assertNotIn("20 崇高石", by_umo["qq:GroupMessage:222"][0])

        # Group 333 (different group) receives NOTHING.
        self.assertNotIn("qq:GroupMessage:333", by_umo)

        # 3rd poll with same IDs -> ZERO duplicate notifications!
        sent_messages.clear()
        await engine.poll_target(target.key)
        self.assertEqual(len(sent_messages), 0)

    async def test_card_image_rendering_and_push(self) -> None:
        client = FakeTradeClient()
        item1 = _sample_fetch_entry(
            "card_1",
            name="Headhunter",
            type_line="Heavy Belt",
            rarity="Unique",
            amount=80,
            currency="divine",
        )
        client.fetch_db = {"card_1": item1}
        client.search_results["fubgun#1234"] = ("q_card", [])

        target = WatchTarget(account="Fubgun#1234", alias="Fubgun", group="热门主播")
        targets = {target.key: target}
        subs = {"qq:GroupMessage:111": ChatSubscription(umo="qq:GroupMessage:111")}
        delivered: list[tuple[str, str, bytes | None]] = []

        async def fake_send(
            umo: str,
            text: str,
            _images: list[str],
            card_png: bytes | None = None,
            _fallback_text: str = "",
        ) -> bool:
            delivered.append((umo, text, card_png))
            return True

        async def fake_persist() -> bool:
            return True

        cfg = {
            "monitor_enabled": True,
            "poe2_session_id": "test_card_sid_1",
            "card_image_enabled": True,
            "show_item_mods": True,
            "max_mods_per_item": 4,
        }
        engine = MarketMonitorEngine(
            client=client,  # type: ignore[arg-type]
            get_config=lambda k, d=None: cfg.get(k, d),
            send_notice=fake_send,
            persist_state=fake_persist,
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions=subs,
        )
        await engine.poll_target(target.key)
        client.search_results["fubgun#1234"] = ("q_card2", ["card_1"])
        await engine.poll_target(target.key)

        self.assertEqual(len(delivered), 1)
        _umo, caption, png_bytes = delivered[0]
        self.assertIn("市集直达", caption)
        assert png_bytes is not None
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        # Also directly verify render_market_card_png helper
        direct_png = render_market_card_png(
            title="Fubgun (Fubgun#1234)",
            subtitle="赛季：Forbidden Rites · 新上架 1 件",
            group_name="热门主播",
            mode_badge="实时推送",
            listings=target.recent_listings,
            hidden_count=2,
        )
        assert direct_png is not None
        self.assertTrue(direct_png.startswith(b"\x89PNG\r\n\x1a\n"))

    async def test_live_websocket_dedup_and_401_fallback(self) -> None:
        client = FakeTradeClient()
        live_item = _sample_fetch_entry("live_99", amount=15, currency="divine")
        client.fetch_db = {"live_99": live_item}
        client.search_results["fubgun#1234"] = ("q_live", [])

        target = WatchTarget(
            account="Fubgun#1234", alias="Fubgun", group="热门主播", live=True
        )
        targets = {target.key: target}
        subs = {"qq:GroupMessage:111": ChatSubscription(umo="qq:GroupMessage:111")}
        sent: list[str] = []

        async def fake_send(
            umo: str,
            text: str,
            _images: list[str],
            _card_png: bytes | None = None,
            _fallback_text: str = "",
        ) -> bool:
            sent.append(text)
            return True

        async def fake_persist() -> bool:
            return True

        cfg = {
            "monitor_enabled": True,
            "poe2_session_id": "secret_sess_123",
            "card_image_enabled": False,
        }
        engine = MarketMonitorEngine(
            client=client,  # type: ignore[arg-type]
            get_config=lambda k, d=None: cfg.get(k, d),
            send_notice=fake_send,
            persist_state=fake_persist,
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions=subs,
        )

        # Establish baseline
        await engine.poll_target(target.key)
        ctx = await engine.refresh_league()
        # Simulate live WebSocket push
        await engine._handle_live_ids(target.key, "q_live", ["live_99"], ctx=ctx)
        self.assertEqual(len(sent), 1)
        self.assertIn("⚡实时", sent[0])

        # Subsequent poll seeing the same ID must NOT re-notify
        client.search_results["fubgun#1234"] = ("q_live", ["live_99"])
        await engine.poll_target(target.key)
        self.assertEqual(len(sent), 1)

        # Simulate expired POESESSID
        engine._mark_session_invalid("secret_sess_123")
        self.assertTrue(engine.session_invalid)
        self.assertEqual(engine._active_session_id(), "")

        # Verify POESESSID prefix sanitization
        self.assertEqual(
            MarketMonitorEngine.sanitize_session_id("Cookie: POESESSID=abc123; cf_clearance=xyz"),
            "abc123",
        )
        self.assertEqual(
            MarketMonitorEngine.sanitize_session_id("POESESSID=deadbeef"),
            "deadbeef",
        )

    async def test_quick_lookup_command_watched_and_adhoc(self) -> None:
        ctx = Context()
        cfg = AstrBotConfig(
            {
                "monitor_enabled": False,
                "card_image_enabled": True,
                "poe2_session_id": "lookup_test_sid",
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        fake_client = FakeTradeClient()
        item = _sample_fetch_entry(
            "sc_1",
            account="RandomGuy#4321",
            name="Headhunter",
            type_line="Heavy Belt",
            rarity="Unique",
            amount=50,
            currency="divine",
        )
        fake_client.fetch_db = {"sc_1": item}
        fake_client.search_results["randomguy#4321"] = ("q_rand", ["sc_1"])
        plugin._client = fake_client  # type: ignore[assignment]
        plugin._engine.client = fake_client  # type: ignore[assignment]
        try:
            await plugin._ensure_state_loaded()
            # Unwatched ad-hoc lookup via /商查
            results = []
            async for out in plugin.cmd_quick_lookup(
                AstrMessageEvent("/商查 RandomGuy#4321")
            ):
                results.append(out)
            self.assertEqual(len(results), 1)
            chain = results[0].chain
            self.assertTrue(isinstance(chain[0].source, bytes))
            self.assertTrue(chain[0].source.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn("市集直达", chain[1].text)
            self.assertIn("/市集添加 RandomGuy#4321", chain[1].text)
        finally:
            await plugin.terminate()

    async def test_cn_server_payload_native_chinese_and_session_command(self) -> None:
        # 1. Verify CN payload uses "securable" and CN trade URL points to poe.game.qq.com
        cn_payload = build_account_search_payload("测试大佬#1234", region="cn")
        self.assertEqual(cn_payload["query"]["status"]["option"], "securable")
        intl_payload = build_account_search_payload("Fubgun#1234", region="international")
        self.assertEqual(intl_payload["query"]["status"]["option"], "any")

        cn_url = build_trade_search_url("周年庆巅峰挑战", "abc123", region="cn")
        self.assertTrue(cn_url.startswith("https://poe.game.qq.com/trade2/search/poe2/"))

        # 2. Verify native CN Chinese item & mod payloads stay pristine
        cn_unique = localize_item_display_name(
            {"name": "猎首", "typeLine": "重革腰带", "baseType": "重革腰带", "rarity": "传奇"}
        )
        self.assertEqual(cn_unique, "猎首 · 重革腰带")
        cn_magic = localize_item_display_name(
            {"name": "", "typeLine": "狂暴的 圣礼束衣", "baseType": "圣礼束衣", "rarity": "魔法"}
        )
        self.assertEqual(cn_magic, "圣礼束衣")
        cn_mods = extract_item_mods(
            {
                "explicitMods": [
                    {"description": "+180 生命上限", "mods": [{"tier": "P1"}]},
                    {"description": "冰霜抗性 +42%", "mods": [{"tier": "S1"}]},
                ]
            },
            max_mods=4,
        )
        self.assertEqual(cn_mods, ["[P1] +180 生命上限", "[S1] 冰霜抗性 +42%"])

        # 3. Verify /市集会话 rejects group chats and works in private chat (per-user pool)
        ctx = Context()
        cfg = AstrBotConfig({"monitor_enabled": False, "server_region": "cn"})
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        try:
            await plugin._ensure_state_loaded()
            grp_out = [
                x
                async for x in plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 my_secret_cookie",
                        is_private=False,
                        sender_id="888",
                    )
                )
            ]
            self.assertIn("仅限【私聊机器人】", grp_out[0])
            self.assertIn("F12", grp_out[0])
            self.assertEqual(plugin._user_sessions, {})

            priv_out = [
                x
                async for x in plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 POESESSID=cn_cookie_999",
                        umo="qq:FriendMessage:888",
                        is_private=True,
                        sender_id="888",
                        sender_name="阿明",
                    )
                )
            ]
            self.assertIn("已安全绑定", priv_out[0])
            self.assertIn("qq:888", plugin._user_sessions)
            self.assertEqual(plugin._user_sessions["qq:888"]["session_id"], "cn_cookie_999")
            self.assertEqual(plugin._engine._active_session_id(), "cn_cookie_999")

            clr_out = [
                x
                async for x in plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 清除",
                        umo="qq:FriendMessage:888",
                        is_private=True,
                        sender_id="888",
                    )
                )
            ]
            self.assertIn("已清除", clr_out[0])
            self.assertNotIn("qq:888", plugin._user_sessions)
        finally:
            await plugin.terminate()

    async def test_web_admin_server_auth_and_api_crud(self) -> None:
        class FakeRequest:
            def __init__(
                self,
                *,
                method: str = "GET",
                path: str = "/",
                body: dict[str, Any] | None = None,
                query: dict[str, str] | None = None,
                match_info: dict[str, str] | None = None,
                cookies: dict[str, str] | None = None,
                headers: dict[str, str] | None = None,
            ) -> None:
                self.method = method
                self.path = path
                self._body = body or {}
                self.query = query or {}
                self.match_info = match_info or {}
                self.cookies = cookies or {}
                self.headers = headers or {}

            async def json(self) -> dict[str, Any]:
                return self._body

        ctx = Context()
        cfg = AstrBotConfig(
            {
                "monitor_enabled": True,
                "poe2_session_id": "web_test_sid_001",
                "webui_enabled": False,
                "webui_password": "secret-pass",
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        fake_client = FakeTradeClient()
        item = _sample_fetch_entry(
            "web_1",
            account="Belton#3929",
            name="Headhunter",
            type_line="Heavy Belt",
            rarity="Unique",
            amount=100,
            currency="divine",
        )
        fake_client.fetch_db = {"web_1": item}
        fake_client.search_results["belton#3929"] = ("q_belton", ["web_1"])
        plugin._client = fake_client  # type: ignore[assignment]
        plugin._engine.client = fake_client  # type: ignore[assignment]

        try:
            await plugin._ensure_state_loaded()
            srv = plugin._web_server

            # 1. HTML index loads cleanly from views/dashboard/index.html with AstrBot bridge
            idx_resp = await srv.handle_index(FakeRequest(path="/"))  # type: ignore[arg-type]
            self.assertEqual(idx_resp.status, 200)
            self.assertIn("PoE2 主播市集监控", idx_resp.text)
            self.assertIn("AstrBotPluginView", idx_resp.text)
            self.assertNotIn("confirm(", idx_resp.text)
            self.assertIn("confirmModal", idx_resp.text)

            # 1b. Native AstrBot sidebar Web APIs registered on context!
            self.assertEqual(plugin._astrbot_web_api_count, 25)
            registered_routes = {r[0]: r[1] for r in ctx.registered_web_apis}
            self.assertIn("/astrbot_plugin_poe2_market_watch/overview", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/targets/bulk", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/sniper", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/sniper/set", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/sold", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/analytics", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/filters", registered_routes)
            self.assertIn("/astrbot_plugin_poe2_market_watch/filters/save", registered_routes)
            native_ov = await registered_routes["/astrbot_plugin_poe2_market_watch/overview"]()
            self.assertEqual(native_ov["status_code"], 200)
            self.assertEqual(native_ov["body"]["status"], "ok")

            # 2. Auth middleware blocks unauthenticated /api/overview
            unauth = await srv._auth_middleware(
                FakeRequest(path="/api/overview"),  # type: ignore[arg-type]
                srv.handle_overview,
            )
            self.assertEqual(unauth.status, 401)

            # 3. Login with wrong password fails, right password sets cookie
            bad_login = await srv.handle_login(
                FakeRequest(method="POST", path="/api/login", body={"password": "wrong"})  # type: ignore[arg-type]
            )
            self.assertEqual(bad_login.status, 401)
            ok_login = await srv.handle_login(
                FakeRequest(method="POST", path="/api/login", body={"password": "secret-pass"})  # type: ignore[arg-type]
            )
            self.assertEqual(ok_login.status, 200)
            auth_cookies = dict(ok_login.cookies)
            self.assertTrue(bool(auth_cookies))

            # 4. Authenticated overview succeeds
            ov_resp = await srv._auth_middleware(
                FakeRequest(path="/api/overview", cookies=auth_cookies),  # type: ignore[arg-type]
                srv.handle_overview,
            )
            self.assertEqual(ov_resp.status, 200)
            self.assertTrue(ov_resp.json_data["ok"])

            # 5. Bulk import + manual check + feed (with price/time sorting & Divine filter)
            bulk_resp = await srv.handle_bulk_targets(
                FakeRequest(
                    method="POST",
                    path="/api/targets/bulk",
                    body={"text": "Belton#3929 | Belton | 做装大佬 | 5d | live"},
                )  # type: ignore[arg-type]
            )
            self.assertEqual(bulk_resp.json_data["data"]["added"], 1)

            chk_resp = await srv.handle_check_target(
                FakeRequest(
                    method="POST",
                    path="/api/targets/check",
                    body={"key": "belton#3929"},
                )  # type: ignore[arg-type]
            )
            self.assertTrue(chk_resp.json_data["ok"])
            self.assertEqual(len(chk_resp.json_data["data"]["listings"]), 1)

            # Inject additional items to verify price_desc / price_asc / time_asc / currency=divine / min_divine
            plugin._targets["belton#3929"].recent_listings.extend(
                [
                    {
                        "id": "web_2",
                        "item_name": "蓝玉",
                        "rarity_zh": "稀有",
                        "price_amount": 50.0,
                        "price_currency": "exalted",
                        "price_text": "50 崇高石",
                        "divine_value": 0.125,
                        "indexed": "2026-12-07T08:00:00Z",
                    },
                    {
                        "id": "web_3",
                        "item_name": "邪恶节杖",
                        "rarity_zh": "稀有",
                        "price_amount": 11000.0,
                        "price_currency": "divine",
                        "price_text": "11000 神圣石",
                        "divine_value": 11000.0,
                        "indexed": "2026-12-05T10:00:00Z",
                    },
                    {
                        "id": "web_4",
                        "item_name": "未标价装备",
                        "rarity_zh": "稀有",
                        "price_amount": None,
                        "price_currency": "",
                        "price_text": "未标价",
                        "divine_value": None,
                        "indexed": "2026-12-07T09:00:00Z",
                    },
                ]
            )

            feed_price_desc = await srv.handle_feed(
                FakeRequest(path="/api/feed", query={"group": "做装大佬", "sort": "price_desc"})  # type: ignore[arg-type]
            )
            self.assertEqual(
                [x["id"] for x in feed_price_desc.json_data["data"]["items"]],
                ["web_3", "web_1", "web_2", "web_4"],
            )

            feed_price_asc = await srv.handle_feed(
                FakeRequest(path="/api/feed", query={"sort": "price_asc"})  # type: ignore[arg-type]
            )
            self.assertEqual(
                [x["id"] for x in feed_price_asc.json_data["data"]["items"]],
                ["web_2", "web_1", "web_3", "web_4"],
            )

            feed_time_asc = await srv.handle_feed(
                FakeRequest(path="/api/feed", query={"sort": "time_asc"})  # type: ignore[arg-type]
            )
            self.assertEqual(
                [x["id"] for x in feed_time_asc.json_data["data"]["items"]],
                ["web_3", "web_1", "web_2", "web_4"],
            )

            feed_divine_only = await srv.handle_feed(
                FakeRequest(
                    path="/api/feed",
                    query={"currency": "divine", "sort": "price_desc", "min_divine": "500"},
                )  # type: ignore[arg-type]
            )
            self.assertEqual(
                [x["id"] for x in feed_divine_only.json_data["data"]["items"]],
                ["web_3"],
            )

            # 6. Web /lookup
            lk_resp = await srv.handle_lookup(
                FakeRequest(method="POST", path="/api/lookup", body={"query": "Belton", "limit": 5})  # type: ignore[arg-type]
            )
            self.assertTrue(lk_resp.json_data["ok"])
            self.assertEqual(lk_resp.json_data["data"]["total"], 1)

            # 7. Subscription edit + test push
            plugin._subscriptions["qq:GroupMessage:999"] = ChatSubscription(
                umo="qq:GroupMessage:999"
            )
            sub_edit = await srv.handle_edit_subscription(
                FakeRequest(
                    method="POST",
                    path="/api/subscriptions/edit",
                    body={
                        "umo": "qq:GroupMessage:999",
                        "subscribe_all": False,
                        "groups": ["做装大佬"],
                        "threshold": "2d",
                    },
                )  # type: ignore[arg-type]
            )
            self.assertEqual(sub_edit.json_data["data"]["min_price_amount"], 2.0)

            test_push = await srv.handle_test_subscription(
                FakeRequest(
                    method="POST",
                    path="/api/subscriptions/test",
                    body={"umo": "qq:GroupMessage:999"},
                )  # type: ignore[arg-type]
            )
            self.assertTrue(test_push.json_data["ok"])
            self.assertEqual(len(ctx.sent), 1)

            # 8. Delete target (including account without #discriminator like NNNNLL)
            plugin._targets["nnnnll"] = WatchTarget(account="NNNNLL", group="默认分组")
            del_resp = await srv.handle_delete_target(
                FakeRequest(method="POST", path="/api/targets/delete", body={"key": "nnnnll"})  # type: ignore[arg-type]
            )
            self.assertTrue(del_resp.json_data["ok"])
            self.assertNotIn("nnnnll", plugin._targets)

            # 9. Session update via Web API
            sess_resp = await srv.handle_set_session(
                FakeRequest(
                    method="POST",
                    path="/api/session",
                    body={"action": "set", "session_id": "POESESSID=web_sid_777"},
                )  # type: ignore[arg-type]
            )
            self.assertTrue(sess_resp.json_data["ok"])
            self.assertEqual(plugin._engine.runtime_session_id, "web_sid_777")
        finally:
            await plugin.terminate()

    async def test_plugin_qq_commands_flow(self) -> None:
        ctx = Context()
        cfg = AstrBotConfig(
            {
                "monitor_enabled": False,
                "preset_targets": "Zizaran#1111 | Ziz | 国际主播 | 1d",
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        try:
            await plugin._ensure_state_loaded()
            # Preset merged automatically
            self.assertIn("zizaran#1111", plugin._targets)

            async def run_cmd(coro_gen) -> str:
                out = []
                async for item in coro_gen:
                    out.append(str(item))
                return "\n".join(out)

            # Bulk add
            res = await run_cmd(
                plugin.cmd_bulk_add(
                    AstrMessageEvent(
                        "/市集批量添加\nFubgun#1234 | Fubgun | 热门主播 | 2d | live\nRuetoo#5678 | 猫哥 | 热门主播 | 50e"
                    )
                )
            )
            self.assertIn("新增 2 人", res)

            # List filtered by group
            lst = await run_cmd(plugin.cmd_list_targets(AstrMessageEvent("/市集列表 热门主播")))
            self.assertIn("Fubgun", lst)
            self.assertIn("猫哥", lst)
            self.assertNotIn("Ziz", lst)

            # Subscribe BEFORE binding personal POESESSID -> blocked with F12 tutorial!
            blocked_sub = await run_cmd(
                plugin.cmd_subscribe(
                    AstrMessageEvent(
                        "/市集订阅 分组:热门主播 min=1d",
                        sender_id="20001",
                        sender_name="小王",
                    )
                )
            )
            self.assertIn("POESESSID", blocked_sub)
            self.assertIn("F12", blocked_sub)
            self.assertIn("/市集会话", blocked_sub)
            self.assertEqual(len(plugin._subscriptions), 0)

            # Bind personal POESESSID via private chat
            bind_res = await run_cmd(
                plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 POESESSID=user_xiaowang_sid",
                        umo="qq:FriendMessage:20001",
                        is_private=True,
                        sender_id="20001",
                        sender_name="小王",
                    )
                )
            )
            self.assertIn("已安全绑定", bind_res)

            # Subscribe group + threshold now succeeds!
            sub_res = await run_cmd(
                plugin.cmd_subscribe(
                    AstrMessageEvent(
                        "/市集订阅 分组:热门主播 min=1d",
                        sender_id="20001",
                        sender_name="小王",
                    )
                )
            )
            self.assertIn("热门主播", sub_res)
            self.assertIn("1 神圣石", sub_res)

            # Adjust threshold
            th_res = await run_cmd(
                plugin.cmd_set_threshold(AstrMessageEvent("/市集门槛 80e"))
            )
            self.assertIn("80 崇高石", th_res)

            # Edit by alias
            edit_res = await run_cmd(
                plugin.cmd_edit_target(
                    AstrMessageEvent("/市集编辑 猫哥 group=做装大佬 live=on min=3d")
                )
            )
            self.assertIn("做装大佬", edit_res)
            self.assertTrue(plugin._targets["ruetoo#5678"].live)

            # Remove by alias
            del_res = await run_cmd(plugin.cmd_remove_target(AstrMessageEvent("/市集删除 猫哥")))
            self.assertIn("已移除", del_res)
            self.assertNotIn("ruetoo#5678", plugin._targets)

            # Remove preset target -> must NOT respawn when /市集列表 runs!
            del_preset = await run_cmd(plugin.cmd_remove_target(AstrMessageEvent("/市集删除 Ziz")))
            self.assertIn("已移除", del_preset)
            self.assertNotIn("zizaran#1111", plugin._targets)
            lst_after_del = await run_cmd(plugin.cmd_list_targets(AstrMessageEvent("/市集列表")))
            self.assertNotIn("Zizaran#1111", lst_after_del)
            self.assertNotIn("zizaran#1111", plugin._targets)

            # Explicitly re-adding deleted preset clears deleted_presets and restores it
            readd = await run_cmd(
                plugin.cmd_add_target(AstrMessageEvent("/市集添加 Zizaran#1111 Ziz 国际主播 1d"))
            )
            self.assertIn("已添加", readd)
            self.assertIn("zizaran#1111", plugin._targets)

            # Unsubscribe
            unsub_res = await run_cmd(plugin.cmd_unsubscribe(AstrMessageEvent("/市集退订")))
            self.assertIn("已取消", unsub_res)
        finally:
            await plugin.terminate()


    async def test_user_session_pool_rotation_and_failover(self) -> None:
        ctx = Context()
        cfg = AstrBotConfig(
            {
                "monitor_enabled": True,
                "require_user_session": True,
                "card_image_enabled": False,
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        fake_client = FakeTradeClient()
        item1 = _sample_fetch_entry("pool_1", account="Belton#3929", amount=12, currency="divine")
        fake_client.fetch_db = {"pool_1": item1}
        fake_client.search_results["belton#3929"] = ("q_pool", ["pool_1"])
        plugin._client = fake_client  # type: ignore[assignment]
        plugin._engine.client = fake_client  # type: ignore[assignment]

        try:
            await plugin._ensure_state_loaded()
            plugin._targets["belton#3929"] = WatchTarget(
                account="Belton#3929", alias="Belton", group="做装大佬"
            )

            async def run_cmd(coro_gen) -> str:
                out = []
                async for item in coro_gen:
                    out.append(str(item))
                return "\n".join(out)

            # Tutorial command works directly
            tut = await run_cmd(plugin.cmd_tutorial(AstrMessageEvent("/市集教程")))
            self.assertIn("F12", tut)
            self.assertIn("POESESSID", tut)

            # Two different users bind their own POESESSIDs in private chat
            r1 = await run_cmd(
                plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 sid_user_A",
                        umo="qq:FriendMessage:3001",
                        is_private=True,
                        sender_id="3001",
                        sender_name="老A",
                    )
                )
            )
            self.assertIn("已安全绑定", r1)

            r2 = await run_cmd(
                plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 sid_user_B",
                        umo="qq:FriendMessage:3002",
                        is_private=True,
                        sender_id="3002",
                        sender_name="老B",
                    )
                )
            )
            self.assertIn("已安全绑定", r2)
            self.assertEqual(plugin._engine.valid_user_session_count(), 2)

            # Two consecutive polls rotate across sid_user_A and sid_user_B
            await plugin._engine.poll_target("belton#3929")
            await plugin._engine.poll_target("belton#3929")
            self.assertEqual(fake_client.used_session_ids[-2:], ["sid_user_A", "sid_user_B"])

            # Now sid_user_A expires (HTTP 401): poll_target must mark A invalid,
            # send a private tutorial reminder to A, and seamlessly fail over to B!
            fake_client.invalid_sessions.add("sid_user_A")
            qid = await plugin._engine.poll_target("belton#3929")
            self.assertEqual(qid, "q_pool")
            self.assertEqual(fake_client.used_session_ids[-2:], ["sid_user_A", "sid_user_B"])
            self.assertTrue(plugin._user_sessions["qq:3001"]["invalid"])
            self.assertEqual(plugin._engine.valid_user_session_count(), 1)
            self.assertFalse(plugin._engine.session_invalid)

            # Let scheduled background notification task run
            await asyncio.sleep(0.05)
            priv_notices = [
                (umo, chain.chain[0].text)
                for umo, chain in ctx.sent
                if umo == "qq:FriendMessage:3001"
            ]
            self.assertEqual(len(priv_notices), 1)
            self.assertIn("老A", priv_notices[0][1])
            self.assertIn("已失效", priv_notices[0][1])
            self.assertIn("F12", priv_notices[0][1])

            # Expired user A trying to subscribe again gets expired tutorial prompt
            exp_sub = await run_cmd(
                plugin.cmd_subscribe(
                    AstrMessageEvent(
                        "/市集订阅",
                        umo="qq:GroupMessage:7777",
                        sender_id="3001",
                        sender_name="老A",
                    )
                )
            )
            self.assertIn("已失效", exp_sub)
            self.assertIn("F12", exp_sub)
            self.assertNotIn("qq:GroupMessage:7777", plugin._subscriptions)
        finally:
            await plugin.terminate()


    async def test_target_owner_and_subscriber_categorization(self) -> None:
        ctx = Context()
        cfg = AstrBotConfig(
            {
                "monitor_enabled": False,
                "require_user_session": False,
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, cfg)
        try:
            await plugin._ensure_state_loaded()

            async def run_cmd(coro_gen) -> str:
                out = []
                async for item in coro_gen:
                    out.append(str(item))
                return "\n".join(out)

            # Admin adds Belton
            await run_cmd(
                plugin.cmd_add_target(
                    AstrMessageEvent(
                        "/市集添加 Belton#3929 Belton 做装大佬 5d",
                        is_admin=True,
                        sender_id="1001",
                        sender_name="我",
                    )
                )
            )
            # Non-admin friend adds FriendSeller
            await run_cmd(
                plugin.cmd_add_target(
                    AstrMessageEvent(
                        "/市集添加 FriendSeller#8888 朋友商人 热门主播 1d",
                        is_admin=False,
                        sender_id="2002",
                        sender_name="阿明",
                    )
                )
            )
            # Admin subscribes privately to Belton; Friend subscribes in group to FriendSeller
            await run_cmd(
                plugin.cmd_subscribe(
                    AstrMessageEvent(
                        "/市集订阅 Belton",
                        umo="qq:FriendMessage:1001",
                        is_admin=True,
                        is_private=True,
                        sender_id="1001",
                        sender_name="我",
                    )
                )
            )
            await run_cmd(
                plugin.cmd_subscribe(
                    AstrMessageEvent(
                        "/市集订阅 朋友商人",
                        umo="qq:GroupMessage:9001",
                        is_admin=False,
                        is_private=False,
                        sender_id="2002",
                        sender_name="阿明",
                    )
                )
            )

            # QQ /市集列表 splits Admin vs Others into two sections
            full_list = await run_cmd(plugin.cmd_list_targets(AstrMessageEvent("/市集列表")))
            self.assertIn("我的 / 管理员名单", full_list)
            self.assertIn("其他群友名单", full_list)
            self.assertIn("阿明", full_list)

            # /市集列表 我的 vs /市集列表 他人
            mine_list = await run_cmd(
                plugin.cmd_list_targets(
                    AstrMessageEvent(
                        "/市集列表 我的",
                        is_admin=True,
                        sender_id="1001",
                        sender_name="我",
                    )
                )
            )
            self.assertIn("Belton#3929", mine_list)
            self.assertNotIn("FriendSeller#8888", mine_list)

            others_list = await run_cmd(
                plugin.cmd_list_targets(
                    AstrMessageEvent(
                        "/市集列表 他人",
                        is_admin=True,
                        sender_id="1001",
                        sender_name="我",
                    )
                )
            )
            self.assertIn("FriendSeller#8888", others_list)
            self.assertNotIn("Belton#3929", others_list)

            # Web Admin API list_targets exposes owner_is_admin + subscribers
            targets_api = await plugin._admin_service.list_targets()
            by_key = {row["key"]: row for row in targets_api}
            self.assertTrue(by_key["belton#3929"]["owner_is_admin"])
            self.assertTrue(by_key["belton#3929"]["my_subscribed"])
            self.assertFalse(by_key["friendseller#8888"]["owner_is_admin"])
            self.assertEqual(by_key["friendseller#8888"]["owner_name"], "阿明")
            self.assertTrue(by_key["friendseller#8888"]["other_subscribed"])
            self.assertEqual(by_key["friendseller#8888"]["subscriber_count"], 1)

            # Feed owner filter separates mine vs others
            plugin._targets["belton#3929"].recent_listings = [
                {"id": "a1", "item_name": "猎首", "indexed": "2026-12-07T10:00:00Z"}
            ]
            plugin._targets["friendseller#8888"].recent_listings = [
                {"id": "b1", "item_name": "蓝玉", "indexed": "2026-12-07T11:00:00Z"}
            ]
            mine_feed = await plugin._admin_service.get_feed(owner="mine")
            others_feed = await plugin._admin_service.get_feed(owner="others")
            self.assertEqual([x["id"] for x in mine_feed["items"]], ["a1"])
            self.assertEqual([x["id"] for x in others_feed["items"]], ["b1"])
        finally:
            await plugin.terminate()


    async def test_price_drop_alert_permissions_session_pool_and_batch(self) -> None:
        # 1. Price drop detection (#2)
        client = FakeTradeClient()
        item_200 = _sample_fetch_entry(
            "drop_1",
            name="Headhunter",
            type_line="Heavy Belt",
            rarity="Unique",
            amount=200,
            currency="divine",
        )
        client.fetch_db = {"drop_1": item_200}
        client.search_results["belton#3929"] = ("q_drop", ["drop_1"])

        target = WatchTarget(account="Belton#3929", alias="Belton", group="做装大佬")
        targets = {target.key: target}
        subs = {"qq:GroupMessage:555": ChatSubscription(umo="qq:GroupMessage:555")}
        notices: list[tuple[str, str, bytes | None]] = []

        async def fake_send(
            umo: str,
            text: str,
            _imgs: list[str],
            card_png: bytes | None = None,
            fallback_text: str = "",
        ) -> bool:
            notices.append((umo, fallback_text or text, card_png))
            return True

        async def fake_persist() -> bool:
            return True

        cfg = {
            "monitor_enabled": True,
            "poe2_session_id": "drop_sid_1",
            "price_drop_alert_enabled": True,
            "price_drop_min_percent": 15,
            "card_image_enabled": True,
        }
        engine = MarketMonitorEngine(
            client=client,  # type: ignore[arg-type]
            get_config=lambda k, d=None: cfg.get(k, d),
            send_notice=fake_send,
            persist_state=fake_persist,
            state_lock=asyncio.Lock(),
            targets=targets,
            subscriptions=subs,
        )

        # Baseline at 200d -> no notification, records known_prices
        await engine.poll_target(target.key)
        self.assertEqual(len(notices), 0)
        self.assertEqual(target.known_prices["drop_1"]["amount"], 200.0)

        # Small drop to 190d (-5% < 15%) -> no alert
        client.fetch_db["drop_1"] = _sample_fetch_entry(
            "drop_1", name="Headhunter", type_line="Heavy Belt", rarity="Unique", amount=190, currency="divine"
        )
        await engine.poll_target(target.key, refresh_recent=True)
        self.assertEqual(len(notices), 0)
        self.assertEqual(target.known_prices["drop_1"]["amount"], 190.0)

        # Big drop to 120d (-36.8% >= 15%) -> fires price drop alert + PNG card!
        client.fetch_db["drop_1"] = _sample_fetch_entry(
            "drop_1", name="Headhunter", type_line="Heavy Belt", rarity="Unique", amount=120, currency="divine"
        )
        await engine.poll_target(target.key, refresh_recent=True)
        self.assertEqual(len(notices), 1)
        self.assertIn("降价捡漏", notices[0][1])
        self.assertIn("120 神圣石", notices[0][1])
        self.assertIn("原 190 神圣石", notices[0][1])
        assert notices[0][2] is not None
        self.assertTrue(notices[0][2].startswith(b"\x89PNG\r\n\x1a\n"))

        # Re-polling at same 120d -> no duplicate alert, and keeps price_dropped badge!
        notices.clear()
        await engine.poll_target(target.key, refresh_recent=True)
        self.assertEqual(len(notices), 0)
        self.assertTrue(target.recent_listings[0].get("price_dropped"))

        # 2. Multi-user permission isolation (#4), Session pool API (#3), Batch targets (#5)
        ctx = Context()
        pcfg = AstrBotConfig(
            {
                "monitor_enabled": False,
                "admin_only_manage": False,
                "require_user_session": True,
            }
        )
        plugin = Poe2MarketWatchPlugin(ctx, pcfg)
        try:
            await plugin._ensure_state_loaded()

            async def run_cmd(coro_gen) -> str:
                return "\n".join([str(x) async for x in coro_gen])

            # Admin adds Belton; Friend adds FriendA
            await run_cmd(
                plugin.cmd_add_target(
                    AstrMessageEvent("/市集添加 Belton#3929 Belton 做装大佬", is_admin=True, sender_id="1", sender_name="管理")
                )
            )
            await run_cmd(
                plugin.cmd_add_target(
                    AstrMessageEvent("/市集添加 FriendA#1111 友A 热门主播", is_admin=False, sender_id="2", sender_name="小李")
                )
            )

            # Non-admin tries to delete/edit/overwrite Admin's Belton -> DENIED!
            deny_del = await run_cmd(
                plugin.cmd_remove_target(
                    AstrMessageEvent("/市集删除 Belton", is_admin=False, sender_id="2", sender_name="小李")
                )
            )
            self.assertIn("权限不足", deny_del)
            self.assertIn("belton#3929", plugin._targets)

            deny_edit = await run_cmd(
                plugin.cmd_edit_target(
                    AstrMessageEvent("/市集编辑 Belton off", is_admin=False, sender_id="2", sender_name="小李")
                )
            )
            self.assertIn("权限不足", deny_edit)
            self.assertTrue(plugin._targets["belton#3929"].enabled)

            # Non-admin CAN edit & delete own target FriendA
            ok_edit = await run_cmd(
                plugin.cmd_edit_target(
                    AstrMessageEvent("/市集编辑 友A min=2d", is_admin=False, sender_id="2", sender_name="小李")
                )
            )
            self.assertIn("已更新", ok_edit)
            self.assertEqual(plugin._targets["frienda#1111"].min_price_amount, 2.0)

            # Session pool API (#3): bind user session, list masked, remind, delete
            await run_cmd(
                plugin.cmd_set_session(
                    AstrMessageEvent(
                        "/市集会话 secret_cookie_xyz987",
                        umo="qq:FriendMessage:2",
                        is_private=True,
                        is_admin=False,
                        sender_id="2",
                        sender_name="小李",
                    )
                )
            )
            sessions = await plugin._admin_service.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["owner_name"], "小李")
            self.assertEqual(sessions[0]["status"], "valid")
            self.assertNotIn("secret_cookie_xyz987", str(sessions))

            rem = await plugin._admin_service.remind_user_session("qq:2")
            self.assertEqual(rem["owner_name"], "小李")
            self.assertTrue(any(u == "qq:FriendMessage:2" for u, _ in ctx.sent))
            # Proactive reminder on valid session should NOT falsely claim rejected/expired
            last_remind_text = ctx.sent[-1][1].chain[0].text
            self.assertIn("管理员提醒你检查并更新", last_remind_text)

            await plugin._admin_service.delete_user_session("qq:2")
            self.assertEqual(await plugin._admin_service.list_sessions(), [])

            # Batch targets API (#5): pause, edit group/owner/threshold, delete
            b_pause = await plugin._admin_service.batch_targets(
                {"action": "pause", "keys": ["belton#3929", "frienda#1111"]}
            )
            self.assertEqual(b_pause["affected"], 2)
            self.assertFalse(plugin._targets["belton#3929"].enabled)

            b_edit = await plugin._admin_service.batch_targets(
                {
                    "action": "edit",
                    "keys": ["belton#3929", "frienda#1111"],
                    "group": "精选大货",
                    "owner_is_admin": True,
                    "threshold": "3d",
                }
            )
            self.assertEqual(b_edit["affected"], 2)
            self.assertEqual(plugin._targets["frienda#1111"].group, "精选大货")
            self.assertTrue(plugin._targets["frienda#1111"].owner_is_admin)
            self.assertEqual(plugin._targets["belton#3929"].min_price_amount, 3.0)

            b_del = await plugin._admin_service.batch_targets(
                {"action": "delete", "keys": ["frienda#1111"]}
            )
            self.assertEqual(b_del["affected"], 1)
            self.assertNotIn("frienda#1111", plugin._targets)
        finally:
            await plugin.terminate()


if __name__ == "__main__":
    unittest.main()
