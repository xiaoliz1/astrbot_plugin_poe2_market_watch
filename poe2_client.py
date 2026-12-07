"""Async HTTP & WebSocket client for PoE2 Trade2 API and Poe2Scout."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import quote

import aiohttp

from .localization import ExchangeRates, update_stat_templates
from .rate_limiter import TradeRateLimiter

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.client")

POE2_TRADE_BASE = "https://www.pathofexile.com"
POE2_SEARCH_URL = f"{POE2_TRADE_BASE}/api/trade2/search/poe2/{{league}}"
POE2_FETCH_URL = f"{POE2_TRADE_BASE}/api/trade2/fetch/{{ids}}?query={{query}}"
POE2_LEAGUES_URL = f"{POE2_TRADE_BASE}/api/trade2/data/leagues"
POE2_LIVE_WS_URL = "wss://www.pathofexile.com/api/trade2/live/poe2/{league}/{query}"
POE2SCOUT_LEAGUES_URL = "https://api.poe2scout.com/poe2/Leagues"
POE2_CN_STATS_URL = "https://poe.game.qq.com/api/trade2/data/stats"

FETCH_BATCH_SIZE = 10
LEAGUE_CACHE_TTL = 600.0
CN_STATS_CACHE_TTL = 86400.0
SCOUT_MAX_BYTES = 2_000_000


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
    source: str = "poe2scout"
    updated_at: float = 0.0


def build_trade_search_url(league: str, query_id: str) -> str:
    """Return a clickable PoE2 official Trade2 search URL."""
    if not league or not query_id:
        return ""
    return (
        f"{POE2_TRADE_BASE}/trade2/search/poe2/"
        f"{quote(league, safe='')}/{quote(query_id, safe='')}"
    )


def build_account_search_payload(account_name: str) -> dict[str, Any]:
    """Construct the PoE2 Trade2 POST payload for a seller account, newest first."""
    return {
        "query": {
            "status": {"option": "any"},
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


class Poe2TradeClient:
    """Rate-limited async client for PoE2 Trade2 Search, Fetch, and Live WS."""

    def __init__(
        self,
        rate_limiter: TradeRateLimiter,
        user_agent: str = "AstrBotPoE2MarketWatch/1.0.0",
        proxy_url: str = "",
    ) -> None:
        self.rate_limiter = rate_limiter
        self._user_agent = user_agent.strip() or "AstrBotPoE2MarketWatch/1.0.0"
        self._proxy_url = proxy_url.strip()
        self._session: aiohttp.ClientSession | None = None
        self._league_lock = asyncio.Lock()
        self._league_cache: LeagueContext | None = None
        self._league_cache_expires = 0.0
        self._cn_stats_expires = 0.0
        self._icon_cache: dict[str, bytes] = {}
        self.last_league_error: str | None = None

    def update_network_config(self, user_agent: str, proxy_url: str) -> None:
        self._user_agent = user_agent.strip() or "AstrBotPoE2MarketWatch/1.0.0"
        self._proxy_url = proxy_url.strip()

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=30)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    def _base_headers(self, session_id: str = "") -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": self._user_agent,
        }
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
        self, league_override: str = "", force_refresh: bool = False
    ) -> LeagueContext:
        """Resolve active PoE2 league name and Divine/Exalted/Chaos rates."""
        now = time.monotonic()
        override = league_override.strip()
        if (
            not force_refresh
            and self._league_cache is not None
            and now < self._league_cache_expires
            and (not override or self._league_cache.league == override)
        ):
            return self._league_cache

        async with self._league_lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._league_cache is not None
                and now < self._league_cache_expires
                and (not override or self._league_cache.league == override)
            ):
                return self._league_cache

            session = await self._ensure_session()
            league_name = override
            rates = ExchangeRates()
            source = "override" if override else "poe2scout"

            # 1. Try Poe2Scout first for both current league and exchange rates.
            scout_err: str | None = None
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
                if override:
                    matched = next(
                        (
                            item
                            for item in payload
                            if isinstance(item, dict)
                            and str(item.get("Value", "")).casefold()
                            == override.casefold()
                        ),
                        None,
                    )
                if matched is None:
                    matched = next(
                        (
                            item
                            for item in payload
                            if isinstance(item, dict) and item.get("IsCurrent") is True
                        ),
                        None,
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
                else:
                    scout_err = "Poe2Scout 未标记当前赛季"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                scout_err = str(exc).replace("\n", " ")[:200]
                LOGGER.warning("读取 Poe2Scout 赛季/汇率失败：%s", scout_err)

            # 2. Fallback to GGG official trade2 leagues endpoint if league still unknown.
            if not league_name:
                try:
                    async with session.get(
                        POE2_LEAGUES_URL,
                        headers=self._base_headers(),
                        **self._proxy_kwargs(),
                    ) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"GGG Leagues HTTP {resp.status}")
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
                                if not name.startswith("HC ")
                                and name not in {"Standard", "Hardcore"}
                            ),
                            poe2_leagues[0] if poe2_leagues else "",
                        )
                        if preferred:
                            league_name = preferred
                            source = "ggg_official"
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    err = str(exc).replace("\n", " ")[:200]
                    LOGGER.warning("读取官网赛季列表失败：%s", err)
                    scout_err = f"{scout_err or ''}; 官网回退失败: {err}".strip("; ")

            if league_name:
                self.last_league_error = None
                self._league_cache = LeagueContext(
                    league=league_name,
                    rates=rates,
                    source=source,
                    updated_at=now,
                )
                self._league_cache_expires = now + LEAGUE_CACHE_TTL
                return self._league_cache

            self.last_league_error = scout_err or "无法识别当前 PoE2 赛季"
            self._league_cache_expires = now + 60.0
            if self._league_cache is not None:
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
        session = await self._ensure_session()
        url = POE2_SEARCH_URL.format(league=quote(league, safe=""))
        payload = build_account_search_payload(account_name)

        await self.rate_limiter.acquire("search")
        headers = self._base_headers(session_id=session_id)
        headers["Content-Type"] = "application/json"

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
                    if session_id and allow_anonymous_fallback:
                        # Retry once anonymously so an expired POESESSID never breaks polling.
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
                        f"PoE2 API 鉴权被拒（HTTP {resp.status}）",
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
        except asyncio.CancelledError:
            raise
        except TradeApiError:
            raise
        except Exception as exc:
            raise TradeApiError(f"连接市集搜索接口失败：{str(exc)[:180]}") from exc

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
    ) -> list[dict[str, Any]]:
        """Fetch full item & price payloads in chunks of up to 10 IDs."""
        if not item_ids:
            return []
        session = await self._ensure_session()
        target_ids = [str(i).strip() for i in item_ids if str(i).strip()][:max_items]
        results: list[dict[str, Any]] = []

        for start in range(0, len(target_ids), FETCH_BATCH_SIZE):
            chunk = target_ids[start : start + FETCH_BATCH_SIZE]
            url = POE2_FETCH_URL.format(
                ids=",".join(quote(item_id, safe="") for item_id in chunk),
                query=quote(query_id, safe=""),
            )
            await self.rate_limiter.acquire("fetch")
            headers = self._base_headers(session_id=session_id)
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

                    if resp.status in {401, 403} and session_id:
                        # Retry this chunk anonymously.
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
            except asyncio.CancelledError:
                raise
            except TradeApiError:
                raise
            except Exception as exc:
                raise TradeApiError(f"拉取物品详情连接失败：{str(exc)[:180]}") from exc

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
        session = await self._ensure_session()
        ws_url = POE2_LIVE_WS_URL.format(
            league=quote(league, safe=""),
            query=quote(query_id, safe=""),
        )
        headers = {
            "User-Agent": self._user_agent,
            "Origin": POE2_TRADE_BASE,
            "Cookie": f"POESESSID={session_id}",
        }
        await self.rate_limiter.acquire("live")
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
