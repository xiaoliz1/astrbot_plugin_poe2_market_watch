"""Async HTTP & WebSocket client for PoE2 Trade2 API and Poe2Scout."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import quote

import aiohttp

from .localization import ExchangeRates, update_stat_templates
from .rate_limiter import TradeRateLimiter

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.client")

POE2_INTL_BASE = "https://www.pathofexile.com"
POE2_CN_BASE = "https://poe.game.qq.com"
POE2_TRADE_BASE = POE2_INTL_BASE  # backward-compat alias
POE2SCOUT_LEAGUES_URL = "https://api.poe2scout.com/poe2/Leagues"
POE2_CN_STATS_URL = f"{POE2_CN_BASE}/api/trade2/data/stats"

FETCH_BATCH_SIZE = 10
LEAGUE_CACHE_TTL = 600.0
CN_STATS_CACHE_TTL = 86400.0
SCOUT_MAX_BYTES = 2_000_000


def normalize_region(raw: Any) -> str:
    """Normalize server region setting to ``"cn"`` or ``"international"``."""
    val = str(raw or "").strip().casefold()
    if val in {"cn", "qq", "tencent", "china", "国服", "腾讯", "腾讯服"}:
        return "cn"
    return "international"


def region_label(region: str) -> str:
    """Return Simplified Chinese display name for the server region."""
    return "国服" if normalize_region(region) == "cn" else "国际服"


def server_http_base(region: str) -> str:
    return POE2_CN_BASE if normalize_region(region) == "cn" else POE2_INTL_BASE


def server_ws_base(region: str) -> str:
    return (
        "wss://poe.game.qq.com"
        if normalize_region(region) == "cn"
        else "wss://www.pathofexile.com"
    )


class TradeApiError(RuntimeError):
    """Base error for PoE2 Trade2 API failures."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SessionAuthError(TradeApiError):
    """Raised when GGG rejects POESESSID with HTTP 401/403."""


class RateLimitHitError(TradeApiError):
    """Raised when GGG returns HTTP 429."""

    def __init__(self, message: str, retry_after: float = 60.0) -> None:
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


@dataclass
class LeagueContext:
    """Resolved current PoE2 league and live currency exchange rates."""

    league: str
    rates: ExchangeRates
    region: str = "international"
    source: str = "poe2scout"
    updated_at: float = 0.0

    @property
    def scoped_league_key(self) -> str:
        return f"{normalize_region(self.region)}:{self.league}"


def build_trade_search_url(
    league: str, query_id: str, region: str = "international"
) -> str:
    """Return a clickable PoE2 official Trade2 search URL for international or CN."""
    if not league or not query_id:
        return ""
    base = server_http_base(region)
    return (
        f"{base}/trade2/search/poe2/"
        f"{quote(league, safe='')}/{quote(query_id, safe='')}"
    )


def build_item_trade_search_url(
    league: str,
    listing: dict[str, Any],
    *,
    account: str = "",
    region: str = "international",
) -> str:
    """Build a direct PoE2 Trade2 ``?q=`` URL pinpointing one specific listing.

    Filters by seller account + exact base ``type`` (+ unique ``name`` when Unique)
    + exact ``ilvl`` (+ ``corrupted`` when corrupted), sorted newest-first, so
    clicking the link lands directly on that item instead of the seller's full shop
    (while staying resilient even if the seller slightly adjusts the price).
    """
    if not league or not isinstance(listing, dict):
        return ""
    seller = str(account or listing.get("account") or "").strip()
    if not seller:
        return ""

    norm_region = normalize_region(region)
    status_opt = "securable" if norm_region == "cn" else "any"
    query_obj: dict[str, Any] = {
        "status": {"option": status_opt},
        "stats": [{"type": "and", "filters": []}],
        "filters": {
            "trade_filters": {
                "disabled": False,
                "filters": {
                    "account": {"input": seller},
                },
            }
        },
    }

    raw_type = str(listing.get("raw_type") or "").strip()
    raw_name = str(listing.get("raw_name") or "").strip()
    rarity = str(listing.get("rarity_zh") or "").strip()
    if raw_type:
        query_obj["type"] = raw_type
    if rarity == "传奇" and raw_name:
        query_obj["name"] = raw_name

    misc_filters: dict[str, Any] = {}
    ilvl = listing.get("ilvl")
    if isinstance(ilvl, int) and ilvl > 0:
        misc_filters["ilvl"] = {"min": ilvl, "max": ilvl}
    if listing.get("corrupted") is True:
        misc_filters["corrupted"] = {"option": "true"}
    if misc_filters:
        query_obj["filters"]["misc_filters"] = {
            "disabled": False,
            "filters": misc_filters,
        }

    payload = {
        "query": query_obj,
        "sort": {"indexed": "desc"},
    }
    base = server_http_base(norm_region)
    q_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"{base}/trade2/search/poe2/{quote(league, safe='')}?q={quote(q_json, safe='')}"


def build_account_search_payload(
    account_name: str, region: str = "international"
) -> dict[str, Any]:
    """Construct the PoE2 Trade2 POST payload for a seller account, newest first.

    Tencent CN PoE2 trade only accepts ``status.option = "securable"`` (立即购买),
    whereas International accepts ``"any"``.
    """
    status_opt = "securable" if normalize_region(region) == "cn" else "any"
    return {
        "query": {
            "status": {"option": status_opt},
            "stats": [{"type": "and", "filters": []}],
            "filters": {
                "trade_filters": {
                    "disabled": False,
                    "filters": {
                        "account": {"input": account_name},
                    },
                }
            },
        },
        "sort": {"indexed": "desc"},
    }


def _extract_error_message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("name")
            if msg:
                return str(msg).replace("\n", " ")[:240]
        elif isinstance(err, str) and err.strip():
            return err.strip().replace("\n", " ")[:240]
    return fallback


def _is_transient_network_error(exc: Exception) -> bool:
    """Return True for transient TCP/TLS/keep-alive errors worth retrying with a fresh session."""
    if isinstance(exc, (OSError, asyncio.TimeoutError)):
        return True
    name = type(exc).__name__.lower()
    if any(
        tok in name
        for tok in (
            "clientconnector",
            "serverdisconnected",
            "clientoserror",
            "clientconnection",
            "timeout",
            "ssl",
        )
    ):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "connection reset",
            "cannot connect to host",
            "server disconnected",
            "session is closed",
            "broken pipe",
            "eof occurred",
            "timed out",
            "ssl:",
        )
    )


def _format_network_error_hint(prefix: str, exc: Exception, has_proxy: bool) -> str:
    raw = str(exc).replace("\n", " ")[:180]
    low = raw.lower()
    if "only http proxies are supported" in low or "socks" in low:
        return f"{prefix}：aiohttp 仅原生支持 http:// 代理，请将 proxy_url 改为 Clash/代理的 HTTP 端口（如 http://127.0.0.1:7890）"
    if "connection reset" in low or "cannot connect to host" in low or "ssl:" in low:
        tip = (
            "当前代理节点 TLS 握手被重置，请切换稳定节点或检查 proxy_url 连通性"
            if has_proxy
            else "直连官网 TLS 被重置/受阻，请在插件设置填写 HTTP 代理 proxy_url（如 http://127.0.0.1:7890）或检查路由代理"
        )
        return f"{prefix}（{tip}）：{raw}"
    return f"{prefix}：{raw}"


class Poe2TradeClient:
    """Rate-limited async client for PoE2 Trade2 Search, Fetch, and Live WS."""

    def __init__(
        self,
        rate_limiter: TradeRateLimiter,
        user_agent: str = "AstrBotPoE2MarketWatch/1.4.0",
        proxy_url: str = "",
        region: str = "international",
    ) -> None:
        self.rate_limiter = rate_limiter
        self._user_agent = user_agent.strip() or "AstrBotPoE2MarketWatch/1.4.0"
        self._proxy_url = proxy_url.strip()
        self._region = normalize_region(region)
        self._session: aiohttp.ClientSession | None = None
        self._session_loop: asyncio.AbstractEventLoop | None = None
        self._league_lock = asyncio.Lock()
        self._league_cache: LeagueContext | None = None
        self._league_cache_expires = 0.0
        self._cn_stats_expires = 0.0
        self._icon_cache: dict[str, bytes] = {}
        self.last_league_error: str | None = None

    @property
    def region(self) -> str:
        return self._region

    def update_network_config(
        self,
        user_agent: str,
        proxy_url: str,
        region: str | None = None,
    ) -> None:
        self._user_agent = user_agent.strip() or "AstrBotPoE2MarketWatch/1.4.0"
        new_proxy = proxy_url.strip()
        if new_proxy != self._proxy_url:
            self._proxy_url = new_proxy
            # Recreate HTTP session so trust_env / connector changes take effect immediately.
            old_session = self._session
            self._session = None
            self._session_loop = None
            if old_session is not None and not old_session.closed:
                try:
                    asyncio.create_task(old_session.close())
                except RuntimeError:
                    pass
        if region is not None:
            new_region = normalize_region(region)
            if new_region != self._region:
                self._region = new_region
                self._league_cache = None
                self._league_cache_expires = 0.0
                self.last_league_error = None

    async def _reset_session(self) -> None:
        old = self._session
        self._session = None
        self._session_loop = None
        if old is not None and not old.closed:
            try:
                await old.close()
            except Exception:
                pass

    async def _ensure_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if (
            self._session is None
            or self._session.closed
            or self._session_loop is not loop
        ):
            timeout = aiohttp.ClientTimeout(total=30)
            connector_cls = getattr(aiohttp, "TCPConnector", None)
            kwargs: dict[str, Any] = {"timeout": timeout}
            if connector_cls is not None:
                # Force IPv4 unless an explicit IPv6 proxy literal is configured:
                # prevents broken Docker/OpenWrt/Clash IPv6 routes from causing `ssl:default [None]`.
                use_ipv4 = not (self._proxy_url and "[" in self._proxy_url)
                try:
                    kwargs["connector"] = connector_cls(
                        family=socket.AF_INET if use_ipv4 else 0,
                        ttl_dns_cache=300,
                        enable_cleanup_closed=True,
                    )
                except TypeError:
                    pass
            # Honor Docker/OS HTTP_PROXY & HTTPS_PROXY automatically when plugin proxy_url is empty.
            kwargs["trust_env"] = not bool(self._proxy_url)
            try:
                self._session = aiohttp.ClientSession(**kwargs)
            except TypeError:
                self._session = aiohttp.ClientSession(timeout=timeout)
            self._session_loop = loop
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None
        self._session_loop = None

    def _base_headers(self, session_id: str = "", *, referer: str = "") -> dict[str, str]:
        base = server_http_base(self._region)
        headers = {
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": self._user_agent,
            "Origin": base,
        }
        if referer:
            headers["Referer"] = referer
        if session_id:
            headers["Cookie"] = f"POESESSID={session_id}"
        return headers

    def _proxy_kwargs(self) -> dict[str, Any]:
        return {"proxy": self._proxy_url} if self._proxy_url else {}

    async def refresh_zh_stats_if_needed(self) -> None:
        """Silently refresh official Simplified Chinese mod templates once per 24h."""
        now = time.monotonic()
        if now < self._cn_stats_expires:
            return
        self._cn_stats_expires = now + 3600.0
        try:
            session = await self._ensure_session()
            async with session.get(
                POE2_CN_STATS_URL,
                headers=self._base_headers(),
                **self._proxy_kwargs(),
            ) as resp:
                if resp.status != 200:
                    return
                payload = await resp.json(content_type=None)
            rows = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                return
            fresh: dict[str, str] = {}
            for grp in rows:
                if not isinstance(grp, dict):
                    continue
                for entry in grp.get("entries", []):
                    if not isinstance(entry, dict):
                        continue
                    sid = str(entry.get("id", "") or "").strip()
                    txt = str(entry.get("text", "") or "").strip()
                    if sid and txt:
                        fresh[sid] = txt
            if fresh:
                updated = update_stat_templates(fresh)
                self._cn_stats_expires = time.monotonic() + CN_STATS_CACHE_TTL
                if updated:
                    LOGGER.info("已更新官方简体中文词缀模板 %d 条。", updated)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.debug("在线刷新简体词缀模板失败（继续使用内置词表）：%s", str(exc)[:120])

    async def download_icons(self, urls: list[str]) -> dict[str, bytes]:
        """Download item icons concurrently with a small in-memory cache."""
        unique_urls = list(
            dict.fromkeys(
                u.strip() for u in urls if isinstance(u, str) and u.startswith(("https://", "http://"))
            )
        )
        if not unique_urls:
            return {}
        result: dict[str, bytes] = {}
        to_fetch: list[str] = []
        for url in unique_urls:
            cached = self._icon_cache.get(url)
            if cached is not None:
                result[url] = cached
            else:
                to_fetch.append(url)
        if not to_fetch:
            return result

        session = await self._ensure_session()
        timeout = aiohttp.ClientTimeout(total=10)
        headers = {"User-Agent": self._user_agent}

        async def _fetch_one(url: str) -> tuple[str, bytes | None]:
            try:
                async with session.get(
                    url, headers=headers, timeout=timeout, **self._proxy_kwargs()
                ) as resp:
                    if resp.status != 200:
                        return url, None
                    data = await resp.content.read(512_000)
                    return (url, data) if data else (url, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                return url, None

        fetched = await asyncio.gather(*(_fetch_one(u) for u in to_fetch))
        for url, data in fetched:
            if data:
                if len(self._icon_cache) >= 256:
                    # Evict oldest entry
                    self._icon_cache.pop(next(iter(self._icon_cache)))
                self._icon_cache[url] = data
                result[url] = data
        return result

    async def resolve_league_context(
        self,
        league_override: str = "",
        force_refresh: bool = False,
        cn_divine_exalted_rate: float = 0.0,
    ) -> LeagueContext:
        """Resolve active PoE2 league name and currency rates for current region."""
        now = time.monotonic()
        override = league_override.strip()
        region = self._region
        if (
            not force_refresh
            and self._league_cache is not None
            and self._league_cache.region == region
            and now < self._league_cache_expires
            and (not override or self._league_cache.league == override)
        ):
            if region == "cn" and cn_divine_exalted_rate > 0:
                self._league_cache.rates.divine_in_exalted = cn_divine_exalted_rate
            return self._league_cache

        async with self._league_lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._league_cache is not None
                and self._league_cache.region == region
                and now < self._league_cache_expires
                and (not override or self._league_cache.league == override)
            ):
                if region == "cn" and cn_divine_exalted_rate > 0:
                    self._league_cache.rates.divine_in_exalted = cn_divine_exalted_rate
                return self._league_cache

            session = await self._ensure_session()
            league_name = override
            rates = ExchangeRates(
                divine_in_exalted=max(0.0, float(cn_divine_exalted_rate or 0.0))
                if region == "cn"
                else 0.0
            )
            source = "override" if override else ("qq_official" if region == "cn" else "poe2scout")
            scout_err: str | None = None

            if region == "cn":
                if not league_name:
                    leagues_url = f"{POE2_CN_BASE}/api/trade2/data/leagues"
                    try:
                        async with session.get(
                            leagues_url,
                            headers=self._base_headers(),
                            **self._proxy_kwargs(),
                        ) as resp:
                            if resp.status != 200:
                                raise RuntimeError(f"国服赛季接口 HTTP {resp.status}")
                            payload = await resp.json(content_type=None)
                        rows = payload.get("result") if isinstance(payload, dict) else None
                        if isinstance(rows, list):
                            poe2_leagues = [
                                str(row.get("id", "")).strip()
                                for row in rows
                                if isinstance(row, dict)
                                and str(row.get("realm", "")).lower() == "poe2"
                                and str(row.get("id", "")).strip()
                            ]
                            preferred = next(
                                (
                                    name
                                    for name in poe2_leagues
                                    if "专家" not in name and name != "永久"
                                ),
                                poe2_leagues[0] if poe2_leagues else "",
                            )
                            if preferred:
                                league_name = preferred
                                source = "qq_official"
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        scout_err = str(exc).replace("\n", " ")[:200]
                        LOGGER.warning("读取国服赛季列表失败：%s", scout_err)
            else:
                # International:
                # 1. Always consult GGG official /api/trade2/data/leagues FIRST for the
                #    authoritative active league (Poe2Scout can lag behind when a league ends,
                #    leaving an expired league with IsCurrent=True and causing HTTP 400 Invalid query).
                official_leagues: list[str] = []
                if not league_name:
                    leagues_url = f"{POE2_INTL_BASE}/api/trade2/data/leagues"
                    try:
                        async with session.get(
                            leagues_url,
                            headers=self._base_headers(),
                            **self._proxy_kwargs(),
                        ) as resp:
                            if resp.status != 200:
                                raise RuntimeError(f"GGG Leagues HTTP {resp.status}")
                            payload = await resp.json(content_type=None)
                        rows = payload.get("result") if isinstance(payload, dict) else None
                        if isinstance(rows, list):
                            official_leagues = [
                                str(row.get("id", "")).strip()
                                for row in rows
                                if isinstance(row, dict)
                                and str(row.get("realm", "")).lower() == "poe2"
                                and str(row.get("id", "")).strip()
                            ]
                            preferred = next(
                                (
                                    name
                                    for name in official_leagues
                                    if not name.startswith("HC ")
                                    and name not in {"Standard", "Hardcore"}
                                ),
                                "Standard"
                                if "Standard" in official_leagues
                                else (official_leagues[0] if official_leagues else ""),
                            )
                            if preferred:
                                league_name = preferred
                                source = "ggg_official"
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        err = str(exc).replace("\n", " ")[:200]
                        LOGGER.warning("读取官网赛季列表失败：%s", err)
                        scout_err = f"官网赛季接口失败: {err}"

                # 2. Query Poe2Scout for live currency exchange rates matching the resolved
                #    league (and as fallback league source only if GGG official failed).
                try:
                    async with session.get(
                        POE2SCOUT_LEAGUES_URL,
                        headers=self._base_headers(),
                        **self._proxy_kwargs(),
                    ) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"Poe2Scout HTTP {resp.status}")
                        raw = await resp.content.read(SCOUT_MAX_BYTES + 1)
                        if len(raw) > SCOUT_MAX_BYTES:
                            raise ValueError("Poe2Scout 响应体积超过限制")
                        payload = json.loads(raw.decode("utf-8"))
                    if not isinstance(payload, list):
                        raise ValueError("Poe2Scout 赛季数据结构无效")

                    matched = None
                    target_league_name = league_name or override
                    if target_league_name:
                        matched = next(
                            (
                                item
                                for item in payload
                                if isinstance(item, dict)
                                and str(item.get("Value", "")).casefold()
                                == target_league_name.casefold()
                            ),
                            None,
                        )
                    if matched is None and not league_name:
                        # Prefer the last non-HC IsCurrent entry if official endpoint was unreachable.
                        current_softcore = [
                            item
                            for item in payload
                            if isinstance(item, dict)
                            and item.get("IsCurrent") is True
                            and not str(item.get("Value", "")).startswith("HC ")
                        ]
                        matched = (
                            current_softcore[-1]
                            if current_softcore
                            else next(
                                (
                                    item
                                    for item in payload
                                    if isinstance(item, dict) and item.get("IsCurrent") is True
                                ),
                                None,
                            )
                        )
                    if matched is not None:
                        if not league_name:
                            val = str(matched.get("Value", "") or "").strip()
                            if val:
                                league_name = val
                                source = "poe2scout"
                        try:
                            div_ex = float(matched.get("DivinePrice") or 0.0)
                            if div_ex > 0:
                                rates.divine_in_exalted = div_ex
                        except (TypeError, ValueError):
                            pass
                        try:
                            div_ch = float(matched.get("ChaosDivinePrice") or 0.0)
                            if div_ch > 0:
                                rates.divine_in_chaos = div_ch
                        except (TypeError, ValueError):
                            pass
                    elif not league_name:
                        scout_err = f"{scout_err or ''}; Poe2Scout 未标记当前赛季".strip("; ")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    err = str(exc).replace("\n", " ")[:200]
                    LOGGER.warning("读取 Poe2Scout 赛季/汇率失败：%s", err)
                    if not league_name:
                        scout_err = f"{scout_err or ''}; Poe2Scout 失败: {err}".strip("; ")

            if league_name:
                self.last_league_error = None
                self._league_cache = LeagueContext(
                    league=league_name,
                    rates=rates,
                    region=region,
                    source=source,
                    updated_at=now,
                )
                self._league_cache_expires = now + LEAGUE_CACHE_TTL
                return self._league_cache

            self.last_league_error = scout_err or f"无法识别当前{region_label(region)} PoE2 赛季"
            self._league_cache_expires = now + 60.0
            if self._league_cache is not None and self._league_cache.region == region:
                return self._league_cache
            raise TradeApiError(self.last_league_error)

    async def search_account_listings(
        self,
        league: str,
        account_name: str,
        *,
        session_id: str = "",
        allow_anonymous_fallback: bool = True,
    ) -> tuple[str, list[str], int]:
        """Search latest market listings for ``account_name`` in ``league``.

        Returns ``(query_id, item_ids, total_count)``.
        """
        region = self._region
        if region == "cn" and not session_id:
            raise SessionAuthError(
                "国服市集必须配置有效的 POESESSID（请在插件设置填写或私聊机器人发送 /市集会话 <POESESSID>）",
                status_code=401,
            )

        base = server_http_base(region)
        encoded_league = quote(league, safe="")
        url = f"{base}/api/trade2/search/poe2/{encoded_league}"
        payload = build_account_search_payload(account_name, region=region)

        await self.rate_limiter.acquire("search")
        headers = self._base_headers(
            session_id=session_id,
            referer=f"{base}/trade2/search/poe2/{encoded_league}",
        )
        headers["Content-Type"] = "application/json"

        data: Any = {}
        max_net_attempts = 3
        for attempt in range(max_net_attempts):
            session = await self._ensure_session()
            try:
                async with session.post(
                    url, json=payload, headers=headers, **self._proxy_kwargs()
                ) as resp:
                    backoff = self.rate_limiter.update_from_headers(
                        "search", resp.headers, resp.status
                    )
                    text = await resp.text()
                    try:
                        data = json.loads(text) if text else {}
                    except json.JSONDecodeError:
                        data = {}

                    if resp.status in {401, 403}:
                        if region != "cn" and session_id and allow_anonymous_fallback:
                            # Retry once anonymously on International so an expired POESESSID never breaks polling.
                            LOGGER.warning(
                                "POESESSID 搜索鉴权失败（HTTP %s），自动降级为免登录搜索。",
                                resp.status,
                            )
                            return await self.search_account_listings(
                                league,
                                account_name,
                                session_id="",
                                allow_anonymous_fallback=False,
                            )
                        raise SessionAuthError(
                            f"{region_label(region)}市集鉴权失败（HTTP {resp.status}），请更新 POESESSID",
                            status_code=resp.status,
                        )
                    if resp.status == 429:
                        raise RateLimitHitError(
                            f"搜索接口触发限流（HTTP 429），已自动冷却 {int(backoff or 60)} 秒",
                            retry_after=backoff or 60.0,
                        )
                    if resp.status >= 400:
                        msg = _extract_error_message(
                            data, f"搜索接口返回 HTTP {resp.status}"
                        )
                        raise TradeApiError(msg, status_code=resp.status)
                break
            except asyncio.CancelledError:
                raise
            except TradeApiError:
                raise
            except Exception as exc:
                if attempt + 1 < max_net_attempts and _is_transient_network_error(exc):
                    await self._reset_session()
                    await asyncio.sleep(1.2 * (attempt + 1))
                    continue
                raise TradeApiError(
                    _format_network_error_hint(
                        "连接市集搜索接口失败", exc, bool(self._proxy_url)
                    )
                ) from exc

        if not isinstance(data, dict) or not isinstance(data.get("result"), list):
            raise TradeApiError(
                _extract_error_message(data, "市集搜索返回了无法识别的数据格式")
            )
        query_id = str(data.get("id", "") or "").strip()
        item_ids = [str(item_id) for item_id in data["result"] if item_id]
        total = int(data.get("total", len(item_ids)) or len(item_ids))
        return query_id, item_ids, total

    async def fetch_listings(
        self,
        query_id: str,
        item_ids: list[str],
        *,
        session_id: str = "",
        max_items: int = 20,
        allow_anonymous_fallback: bool = True,
    ) -> list[dict[str, Any]]:
        """Fetch full item & price payloads in chunks of up to 10 IDs."""
        if not item_ids:
            return []
        target_ids = [str(i).strip() for i in item_ids if str(i).strip()][:max_items]
        results: list[dict[str, Any]] = []

        region = self._region
        base = server_http_base(region)
        for start in range(0, len(target_ids), FETCH_BATCH_SIZE):
            chunk = target_ids[start : start + FETCH_BATCH_SIZE]
            ids_part = ",".join(quote(item_id, safe="") for item_id in chunk)
            url = f"{base}/api/trade2/fetch/{ids_part}?query={quote(query_id, safe='')}"
            await self.rate_limiter.acquire("fetch")
            headers = self._base_headers(session_id=session_id)
            data: Any = {}
            max_net_attempts = 3
            for attempt in range(max_net_attempts):
                session = await self._ensure_session()
                try:
                    async with session.get(
                        url, headers=headers, **self._proxy_kwargs()
                    ) as resp:
                        backoff = self.rate_limiter.update_from_headers(
                            "fetch", resp.headers, resp.status
                        )
                        text = await resp.text()
                        try:
                            data = json.loads(text) if text else {}
                        except json.JSONDecodeError:
                            data = {}

                        if resp.status in {401, 403}:
                            if region != "cn" and session_id and allow_anonymous_fallback:
                                # Retry this chunk anonymously on International.
                                async with session.get(
                                    url,
                                    headers=self._base_headers(session_id=""),
                                    **self._proxy_kwargs(),
                                ) as retry_resp:
                                    self.rate_limiter.update_from_headers(
                                        "fetch", retry_resp.headers, retry_resp.status
                                    )
                                    if retry_resp.status != 200:
                                        raise TradeApiError(
                                            f"拉取物品详情失败（HTTP {retry_resp.status}）",
                                            status_code=retry_resp.status,
                                        )
                                    data = await retry_resp.json(content_type=None)
                            else:
                                raise SessionAuthError(
                                    f"{region_label(region)}拉取详情鉴权失败（HTTP {resp.status}），请更新 POESESSID",
                                    status_code=resp.status,
                                )
                        elif resp.status == 429:
                            raise RateLimitHitError(
                                f"详情接口触发限流（HTTP 429），已冷却 {int(backoff or 60)} 秒",
                                retry_after=backoff or 60.0,
                            )
                        elif resp.status >= 400:
                            msg = _extract_error_message(
                                data, f"拉取物品详情失败（HTTP {resp.status}）"
                            )
                            raise TradeApiError(msg, status_code=resp.status)
                    break
                except asyncio.CancelledError:
                    raise
                except TradeApiError:
                    raise
                except Exception as exc:
                    if attempt + 1 < max_net_attempts and _is_transient_network_error(exc):
                        await self._reset_session()
                        await asyncio.sleep(1.2 * (attempt + 1))
                        continue
                    raise TradeApiError(
                        _format_network_error_hint(
                            "拉取物品详情连接失败", exc, bool(self._proxy_url)
                        )
                    ) from exc

            entries = data.get("result") if isinstance(data, dict) else None
            if isinstance(entries, list):
                results.extend(entry for entry in entries if isinstance(entry, dict))

        return results

    async def stream_live_ids(
        self,
        league: str,
        query_id: str,
        session_id: str,
        *,
        on_connected: Any = None,
    ) -> AsyncIterator[list[str]]:
        """Yield batches of newly listed item IDs from PoE2 Trade2 Live WebSocket."""
        if not session_id:
            raise SessionAuthError("未配置 POESESSID，无法建立实时 WebSocket 连接")
        region = self._region
        ws_url = (
            f"{server_ws_base(region)}/api/trade2/live/poe2/"
            f"{quote(league, safe='')}/{quote(query_id, safe='')}"
        )
        headers = {
            "User-Agent": self._user_agent,
            "Origin": server_http_base(region),
            "Cookie": f"POESESSID={session_id}",
        }
        await self.rate_limiter.acquire("live")
        session = await self._ensure_session()
        try:
            async with session.ws_connect(
                ws_url,
                headers=headers,
                heartbeat=30.0,
                **self._proxy_kwargs(),
            ) as ws:
                connected_notified = False
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            payload = json.loads(msg.data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(payload, dict):
                            if payload.get("auth") is False:
                                raise SessionAuthError("实时推送认证失败，POESESSID 无效")
                            if not connected_notified and (
                                payload.get("auth") is True or "new" in payload
                            ):
                                connected_notified = True
                                if callable(on_connected):
                                    on_connected()
                            new_ids = payload.get("new")
                            if isinstance(new_ids, list) and new_ids:
                                yield [str(x) for x in new_ids if x]
                    elif msg.type in {
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSING,
                        aiohttp.WSMsgType.ERROR,
                    }:
                        break
        except aiohttp.WSServerHandshakeError as exc:
            if exc.status in {401, 403}:
                raise SessionAuthError(
                    f"实时 WebSocket 鉴权失败（HTTP {exc.status}），POESESSID 可能已过期",
                    status_code=exc.status,
                ) from exc
            if exc.status == 429:
                raise RateLimitHitError(
                    "实时 WebSocket 连接数或频率触发限流（HTTP 429）",
                    retry_after=60.0,
                ) from exc
            raise TradeApiError(
                f"实时 WebSocket 握手失败（HTTP {exc.status}）",
                status_code=exc.status,
            ) from exc
