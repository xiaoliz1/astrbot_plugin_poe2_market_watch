"""Hybrid monitoring engine: rate-limited round-robin polling + optional live WebSocket."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
from datetime import datetime
import time
from typing import Any, Awaitable, Callable

from .card_renderer import ensure_cjk_font_available, render_market_card_png
from .formatter import format_listing_notification
from .localization import ExchangeRates, canonical_currency
from .models import (
    COLD_STREAK_THRESHOLD,
    KNOWN_PRICES_LIMIT,
    RECENT_LISTINGS_LIMIT,
    SEEN_IDS_LIMIT,
    SOLD_HISTORY_LIMIT,
    ChatSubscription,
    WatchTarget,
    compute_listing_duration_seconds,
    format_duration_zh,
    is_likely_relist,
    listing_meets_threshold,
    match_sniper_keywords,
    normalize_fetched_listing,
)
from .poe2_client import (
    LeagueContext,
    Poe2TradeClient,
    RateLimitHitError,
    SessionAuthError,
    TradeApiError,
    build_trade_search_url,
    normalize_region,
    region_label,
)

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.monitor")

SendNoticeCallback = Callable[[str, str, list[str], bytes | None, str], Awaitable[bool]]
PersistStateCallback = Callable[[], Awaitable[bool]]
ConfigGetter = Callable[[str, Any], Any]
SessionInvalidNotifyCallback = Callable[[str, str], Awaitable[Any]]
SniperKeywordsGetter = Callable[[], list[str]]

MAX_NEW_FETCH_PER_CYCLE = 20
LIVE_MAX_HARD_CAP = 18
PRICE_DROP_CHECK_INTERVAL_SECONDS = 300.0
COLD_RECHECK_SECONDS = 600.0
MISSING_CONFIRM_POLLS = 2
BULK_DELIST_COUNT = 5
BULK_DELIST_RATIO = 0.5
GGG_SEARCH_TRUNCATION_LIMIT = 100


class MarketMonitorEngine:
    """Coordinates polling, WebSocket live streams, deduplication, and QQ dispatch."""

    def __init__(
        self,
        *,
        client: Poe2TradeClient,
        get_config: ConfigGetter,
        send_notice: SendNoticeCallback,
        persist_state: PersistStateCallback,
        state_lock: asyncio.Lock,
        targets: dict[str, WatchTarget],
        subscriptions: dict[str, ChatSubscription],
        user_sessions: dict[str, dict[str, Any]] | None = None,
        on_user_session_invalid: SessionInvalidNotifyCallback | None = None,
        get_sniper_keywords: SniperKeywordsGetter | None = None,
    ) -> None:
        self.client = client
        self._get_config = get_config
        self._send_notice = send_notice
        self._persist_state = persist_state
        self._state_lock = state_lock
        self.targets = targets
        self.subscriptions = subscriptions
        self.user_sessions: dict[str, dict[str, Any]] = (
            user_sessions if user_sessions is not None else {}
        )
        self._on_user_session_invalid = on_user_session_invalid
        self._get_sniper_keywords = get_sniper_keywords

        self._poll_task: asyncio.Task[None] | None = None
        self._live_tasks: dict[str, asyncio.Task[None]] = {}
        self._active_live_keys: set[str] = set()
        self._target_locks: dict[str, asyncio.Lock] = {}
        self._last_price_check_at: dict[str, float] = {}
        self._first_missing_at: dict[tuple[str, str], str] = {}
        self._stopped = False

        self.session_invalid = False
        self._invalid_session_fp = ""
        self._invalid_admin_fps: set[str] = set()
        self._rr_session_cursor = 0
        self.last_live_error: str | None = None
        self.runtime_session_id = ""
        self.current_region = "international"
        self.current_league = ""
        self.current_rates = ExchangeRates()

    def _target_lock(self, key: str) -> asyncio.Lock:
        lock = self._target_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._target_locks[key] = lock
        return lock

    @property
    def active_live_keys(self) -> set[str]:
        return set(self._active_live_keys)

    def _bool_cfg(self, key: str, default: bool = False) -> bool:
        val = self._get_config(key, default)
        if isinstance(val, str):
            return val.strip().casefold() in {"1", "true", "yes", "on", "是"}
        return bool(val)

    def _int_cfg(self, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(self._get_config(key, default))
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))

    def _float_cfg(self, key: str, default: float = 0.0) -> float:
        try:
            value = float(self._get_config(key, default))
        except (TypeError, ValueError):
            value = default
        return max(0.0, value)

    def _str_cfg(self, key: str, default: str = "") -> str:
        return str(self._get_config(key, default) or "").strip()

    @staticmethod
    def _fingerprint(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @staticmethod
    def sanitize_session_id(raw: str) -> str:
        """Normalize POESESSID input even if user pasted ``POESESSID=...`` or ``Cookie: ...``."""
        value = str(raw or "").strip()
        if not value:
            return ""
        if value.casefold().startswith("cookie:"):
            value = value.split(":", 1)[1].strip()
        # Handle full cookie string containing multiple keys
        for part in value.split(";"):
            seg = part.strip()
            if seg.casefold().startswith("poesessid="):
                value = seg.split("=", 1)[1].strip()
                break
        else:
            value = value.split(";", 1)[0].strip()
        if any(ch.isspace() or ord(ch) < 32 for ch in value):
            return ""
        return value

    def configured_region(self) -> str:
        return normalize_region(self._get_config("server_region", "international"))

    def set_runtime_session_id(self, raw: str) -> str:
        """Set or clear a runtime POESESSID saved via WebUI / admin."""
        cleaned = self.sanitize_session_id(raw)
        self.runtime_session_id = cleaned
        if cleaned:
            self._invalid_admin_fps.discard(self._fingerprint(cleaned))
            self.session_invalid = False
            self._invalid_session_fp = ""
            self.last_live_error = None
        return cleaned

    def user_session_status(self, user_key: str) -> tuple[bool, bool]:
        """Return ``(has_session, is_invalid)`` for a specific QQ user."""
        entry = self.user_sessions.get(user_key)
        if not isinstance(entry, dict):
            return False, False
        sid = self.sanitize_session_id(str(entry.get("session_id", "") or ""))
        if not sid:
            return False, False
        fp = self._fingerprint(sid)
        is_invalid = bool(entry.get("invalid")) and entry.get("invalid_fp") == fp
        return True, is_invalid

    def valid_user_session_count(self) -> int:
        count = 0
        for entry in self.user_sessions.values():
            if not isinstance(entry, dict):
                continue
            sid = self.sanitize_session_id(str(entry.get("session_id", "") or ""))
            if not sid:
                continue
            if entry.get("invalid") and entry.get("invalid_fp") == self._fingerprint(sid):
                continue
            count += 1
        return count

    def _valid_session_pool(self) -> list[str]:
        """Collect all valid unique POESESSIDs across admin config and bound users."""
        candidates: list[str] = []
        for raw_admin in (self.runtime_session_id, self._str_cfg("poe2_session_id", "")):
            sid = self.sanitize_session_id(raw_admin)
            if not sid:
                continue
            fp = self._fingerprint(sid)
            if fp in self._invalid_admin_fps:
                continue
            if self.session_invalid and self._invalid_session_fp == fp:
                continue
            if sid not in candidates:
                candidates.append(sid)

        for entry in self.user_sessions.values():
            if not isinstance(entry, dict):
                continue
            sid = self.sanitize_session_id(str(entry.get("session_id", "") or ""))
            if not sid:
                continue
            fp = self._fingerprint(sid)
            if entry.get("invalid") and entry.get("invalid_fp") == fp:
                continue
            if sid not in candidates:
                candidates.append(sid)

        if candidates:
            self.session_invalid = False
        return candidates

    def has_any_configured_session(self) -> bool:
        if self.sanitize_session_id(self.runtime_session_id):
            return True
        if self.sanitize_session_id(self._str_cfg("poe2_session_id", "")):
            return True
        for entry in self.user_sessions.values():
            if isinstance(entry, dict) and self.sanitize_session_id(
                str(entry.get("session_id", "") or "")
            ):
                return True
        return False

    def _active_session_id(self, slot_index: int | None = None) -> str:
        pool = self._valid_session_pool()
        if not pool:
            if not self.has_any_configured_session():
                self.session_invalid = False
                self._invalid_session_fp = ""
            return ""
        if slot_index is not None:
            return pool[slot_index % len(pool)]
        sid = pool[self._rr_session_cursor % len(pool)]
        self._rr_session_cursor = (self._rr_session_cursor + 1) % max(1, len(pool))
        return sid

    def _mark_session_invalid(self, session_id: str, reason: str = "") -> None:
        if not session_id:
            return
        fp = self._fingerprint(session_id)
        matched_user_notifies: list[tuple[str, str]] = []

        # 1. Check user session pool entries
        for entry in self.user_sessions.values():
            if not isinstance(entry, dict):
                continue
            sid = self.sanitize_session_id(str(entry.get("session_id", "") or ""))
            if sid and self._fingerprint(sid) == fp:
                already_marked = bool(entry.get("invalid")) and entry.get("invalid_fp") == fp
                entry["invalid"] = True
                entry["invalid_fp"] = fp
                if not already_marked:
                    private_umo = str(entry.get("private_umo", "") or "").strip()
                    owner_name = str(entry.get("owner_name", "") or "群友").strip()
                    if private_umo:
                        matched_user_notifies.append((private_umo, owner_name))

        # 2. Check admin / WebUI sessions
        for raw_admin in (self.runtime_session_id, self._str_cfg("poe2_session_id", "")):
            sid = self.sanitize_session_id(raw_admin)
            if sid and self._fingerprint(sid) == fp:
                self._invalid_admin_fps.add(fp)

        # Schedule async persistence & private user notification without blocking sync caller
        if matched_user_notifies:
            try:
                asyncio.create_task(self._persist_state_safe())
                if callable(self._on_user_session_invalid):
                    for private_umo, owner_name in matched_user_notifies:
                        asyncio.create_task(
                            self._on_user_session_invalid(private_umo, owner_name)
                        )
            except RuntimeError:
                pass

        # Only mark global session_invalid when NO healthy session remains in pool
        if not self._valid_session_pool():
            self.session_invalid = True
            self._invalid_session_fp = fp
            if self.configured_region() == "cn":
                self.last_live_error = (
                    reason or "国服 POESESSID 已全部失效（HTTP 401/403），轮询与实时监控已暂停"
                )
                LOGGER.warning("国服 POESESSID 鉴权失效，已暂停监控，等待重新配置。")
            else:
                self.last_live_error = (
                    reason or "POESESSID 鉴权失效（HTTP 401/403），已回退免登录轮询"
                )
                LOGGER.warning(
                    "POESESSID 鉴权失效，已暂停 WebSocket 实时监听并自动回退为免登录轮询。"
                )
        else:
            LOGGER.warning("会话池中一个 POESESSID 已失效，已自动切换其他有效会话继续运行。")

    async def _persist_state_safe(self) -> None:
        try:
            async with self._state_lock:
                await self._persist_state()
        except Exception:
            LOGGER.debug("异步持久化会话状态失败")

    async def search_and_fetch_once(
        self,
        ctx: LeagueContext,
        account_name: str,
        *,
        limit: int = 8,
    ) -> tuple[str, list[dict[str, Any]], int]:
        """Run a one-shot account search + fetch using the POESESSID pool with failover."""
        allow_anon = (ctx.region != "cn") and (
            not self._bool_cfg("require_user_session", True)
        )
        max_attempts = max(2, min(5, len(self._valid_session_pool()) + 1))
        query_id = ""
        item_ids: list[str] = []
        total = 0
        session_id = ""

        for _attempt in range(max_attempts):
            session_id = self._active_session_id()
            if not session_id and not allow_anon:
                raise SessionAuthError(
                    "尚无可用的 POESESSID，请先私聊机器人发送 /市集会话 <POESESSID> 绑定。",
                    status_code=401,
                )
            try:
                query_id, item_ids, total = await self.client.search_account_listings(
                    ctx.league,
                    account_name,
                    session_id=session_id,
                    allow_anonymous_fallback=allow_anon,
                )
                break
            except SessionAuthError as exc:
                if session_id:
                    self._mark_session_invalid(session_id, str(exc))
                    if self._valid_session_pool():
                        continue
                raise

        if not item_ids:
            return query_id, [], total

        raw_entries: list[dict[str, Any]] = []
        for _attempt in range(max_attempts):
            try:
                raw_entries = await self.client.fetch_listings(
                    query_id,
                    item_ids[:limit],
                    session_id=session_id,
                    max_items=limit,
                    allow_anonymous_fallback=allow_anon,
                )
                break
            except SessionAuthError as exc:
                if session_id:
                    self._mark_session_invalid(session_id, str(exc))
                    next_sid = self._active_session_id()
                    if next_sid:
                        session_id = next_sid
                        continue
                raise

        return query_id, raw_entries, total

    def start(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._stopped = False
            self._poll_task = asyncio.create_task(self._main_loop())

    async def stop(self) -> None:
        self._stopped = True
        tasks: list[asyncio.Task[Any]] = []
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            tasks.append(self._poll_task)
        for task in list(self._live_tasks.values()):
            if not task.done():
                task.cancel()
            tasks.append(task)
        self._live_tasks.clear()
        self._active_live_keys.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def refresh_league(self, force: bool = False) -> LeagueContext:
        region = self.configured_region()
        self.current_region = region
        self.client.update_network_config(
            user_agent=self._str_cfg("user_agent", "AstrBotPoE2MarketWatch/1.4.0"),
            proxy_url=self._str_cfg("proxy_url", ""),
            region=region,
        )
        if region != "cn":
            refresh_stats = getattr(self.client, "refresh_zh_stats_if_needed", None)
            if callable(refresh_stats):
                await refresh_stats()
        cn_rate = self._float_cfg("cn_divine_exalted_rate", 0.0)
        ctx = await self.client.resolve_league_context(
            league_override=self._str_cfg("league_override", ""),
            force_refresh=force,
            cn_divine_exalted_rate=cn_rate,
        )
        self.current_league = ctx.league
        self.current_rates = ctx.rates
        return ctx

    async def _main_loop(self) -> None:
        not_ready_logged = False
        while not self._stopped:
            try:
                if not self._bool_cfg("monitor_enabled", False):
                    await self._stop_all_live_workers()
                    if not not_ready_logged:
                        LOGGER.info(
                            "PoE2 市集监控未启用：请在插件配置中开启 monitor_enabled。"
                        )
                        not_ready_logged = True
                    await asyncio.sleep(10.0)
                    continue
                not_ready_logged = False

                try:
                    ctx = await self.refresh_league()
                except TradeApiError as exc:
                    LOGGER.warning("当前赛季识别失败，60秒后重试：%s", exc)
                    await asyncio.sleep(60.0)
                    continue

                region = self.configured_region()
                require_session = region == "cn" or self._bool_cfg(
                    "require_user_session", True
                )
                if require_session and not self._valid_session_pool():
                    await self._stop_all_live_workers()
                    await asyncio.sleep(15.0)
                    continue

                await self._reconcile_live_workers(ctx.league)

                poll_keys = await self._select_poll_queue()
                if not poll_keys:
                    await asyncio.sleep(15.0)
                    continue

                cycle_seconds = self._int_cfg("poll_interval_seconds", 60, 30, 3600)
                pacing = max(2.5, cycle_seconds / max(1, len(poll_keys)))

                for key in poll_keys:
                    if self._stopped or not self._bool_cfg("monitor_enabled", False):
                        break
                    # Skip if a live WebSocket is actively connected for this target.
                    if key in self._active_live_keys:
                        continue
                    started = asyncio.get_running_loop().time()
                    await self.poll_target(key, ctx=ctx)
                    elapsed = asyncio.get_running_loop().time() - started
                    sleep_time = max(0.0, pacing - elapsed)
                    if sleep_time > 0:
                        await asyncio.sleep(min(sleep_time, 30.0))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning("市集监控主循环异常：%s", str(exc)[:300])
                await asyncio.sleep(15.0)

    async def _select_poll_queue(self) -> list[str]:
        """Order enabled targets oldest-checked first while throttling cold 0-listing accounts."""
        now = datetime.now().astimezone()
        async with self._state_lock:
            candidates = [
                t
                for t in self.targets.values()
                if t.enabled and t.key not in self._active_live_keys
            ]
        due: list[WatchTarget] = []
        for t in candidates:
            if t.is_cold and t.last_checked_at:
                try:
                    last_dt = datetime.fromisoformat(t.last_checked_at)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.astimezone()
                    if (now - last_dt).total_seconds() < COLD_RECHECK_SECONDS:
                        continue
                except ValueError:
                    pass
            due.append(t)
        # Never-checked targets first, then oldest last_checked_at.
        due.sort(key=lambda t: (t.last_checked_at is not None, t.last_checked_at or ""))
        return [t.key for t in due]

    async def _stop_all_live_workers(self) -> None:
        if not self._live_tasks:
            return
        tasks = list(self._live_tasks.values())
        self._live_tasks.clear()
        self._active_live_keys.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def trigger_reconcile(self) -> None:
        """Schedule an immediate live-worker reconciliation after target changes."""
        if self._stopped or not self._bool_cfg("monitor_enabled", False):
            return
        if not self.current_league:
            return
        try:
            asyncio.create_task(self._reconcile_live_workers(self.current_league))
        except RuntimeError:
            pass

    async def _reconcile_live_workers(self, league: str) -> None:
        """Start/stop WebSocket live-search workers when explicitly enabled."""
        session_id = self._active_session_id()
        live_enabled = self._bool_cfg("live_search_enabled", False)
        if not session_id or not live_enabled:
            await self._stop_all_live_workers()
            return

        max_live = self._int_cfg("live_search_max_accounts", 10, 1, LIVE_MAX_HARD_CAP)
        async with self._state_lock:
            enabled_targets = [t for t in self.targets.values() if t.enabled]
        # Priority: explicitly marked live=True first, then auto-fill remaining WS slots!
        explicit_live = sorted(
            [t for t in enabled_targets if t.live],
            key=lambda t: (t.group, t.alias or t.account),
        )
        auto_live = sorted(
            [t for t in enabled_targets if not t.live],
            key=lambda t: (t.group, t.alias or t.account),
        )
        desired_targets = (explicit_live + auto_live)[:max_live]
        desired_keys = {t.key for t in desired_targets}

        # Cancel workers no longer desired.
        for key in list(self._live_tasks.keys()):
            task = self._live_tasks[key]
            if key not in desired_keys or task.done():
                if not task.done():
                    task.cancel()
                self._live_tasks.pop(key, None)
                self._active_live_keys.discard(key)

        # Spawn workers for desired targets.
        for key in desired_keys:
            if key not in self._live_tasks:
                self._live_tasks[key] = asyncio.create_task(
                    self._live_worker(key, league)
                )

    async def _live_worker(self, target_key: str, league: str) -> None:
        backoff = 5.0
        while not self._stopped:
            session_id = self._active_session_id()
            if not session_id or not self._bool_cfg("monitor_enabled", False):
                break
            async with self._state_lock:
                target = self.targets.get(target_key)
                if target is None or not target.enabled:
                    break
                account_name = target.account

            try:
                ctx = await self.refresh_league()
                if ctx.league != league:
                    league = ctx.league

                # Ensure baseline + valid query_id before attaching WebSocket.
                query_id = await self.poll_target(
                    target_key, ctx=ctx, source_mode="live"
                )
                if not query_id:
                    await asyncio.sleep(min(backoff, 60.0))
                    backoff = min(backoff * 2.0, 120.0)
                    continue

                def _on_ws_connected() -> None:
                    self._active_live_keys.add(target_key)
                    self.last_live_error = None
                    LOGGER.info(
                        "已建立实时 WebSocket 监控：%s（赛季：%s）",
                        account_name,
                        league,
                    )

                backoff = 5.0
                async for new_ids in self.client.stream_live_ids(
                    league=league,
                    query_id=query_id,
                    session_id=session_id,
                    on_connected=_on_ws_connected,
                ):
                    await self._handle_live_ids(
                        target_key, query_id, new_ids, ctx=await self.refresh_league()
                    )

                # Clean server-side WS close: wait before reconnecting to avoid tight loops.
                if not self._stopped:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 60.0)

            except asyncio.CancelledError:
                self._active_live_keys.discard(target_key)
                raise
            except SessionAuthError as exc:
                self._active_live_keys.discard(target_key)
                self._mark_session_invalid(session_id, str(exc))
                break
            except RateLimitHitError as exc:
                self._active_live_keys.discard(target_key)
                self.last_live_error = str(exc)
                LOGGER.warning("实时监听限流（%s）：%s", account_name, exc)
                await asyncio.sleep(max(30.0, exc.retry_after))
            except Exception as exc:
                self._active_live_keys.discard(target_key)
                self.last_live_error = f"{account_name}: {str(exc)[:140]}"
                LOGGER.warning(
                    "实时监听断开（%s），%.0f秒后重连：%s",
                    account_name,
                    backoff,
                    str(exc)[:180],
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 120.0)
            finally:
                self._active_live_keys.discard(target_key)

    async def _handle_live_ids(
        self,
        target_key: str,
        query_id: str,
        incoming_ids: list[str],
        *,
        ctx: LeagueContext,
    ) -> None:
        async with self._target_lock(target_key):
            async with self._state_lock:
                target = self.targets.get(target_key)
                if target is None or not target.enabled:
                    return
                scoped_league = ctx.scoped_league_key
                if target.league_name and target.league_name not in {scoped_league, ctx.league}:
                    target.reset_for_league(scoped_league)
                seen_set = set(target.seen_ids)
                unseen = [i for i in incoming_ids if i not in seen_set]
                target_snapshot = copy.deepcopy(target)
            if not unseen:
                return

            session_id = self._active_session_id()
            try:
                raw_entries = await self.client.fetch_listings(
                    query_id,
                    unseen[:MAX_NEW_FETCH_PER_CYCLE],
                    session_id=session_id,
                    max_items=MAX_NEW_FETCH_PER_CYCLE,
                )
            except SessionAuthError as exc:
                self._mark_session_invalid(session_id, str(exc))
                return
            except TradeApiError as exc:
                LOGGER.warning("实时拉取详情失败（%s）：%s", target_snapshot.account, exc)
                return

            await self._commit_and_notify(
                target_key=target_key,
                ctx=ctx,
                query_id=query_id,
                all_current_ids=unseen,
                raw_new_entries=raw_entries,
                source_mode="live",
            )

    @staticmethod
    def _record_known_price(target: WatchTarget, item: dict[str, Any]) -> None:
        item_id = str(item.get("id", "") or "").strip()
        amt = item.get("price_amount")
        cur = canonical_currency(str(item.get("price_currency", "") or ""))
        if not item_id or amt is None or not cur:
            return
        try:
            famt = float(amt)
        except (TypeError, ValueError):
            return
        if famt <= 0:
            return
        target.known_prices[item_id] = {
            "amount": famt,
            "currency": cur,
            "divine": item.get("divine_value"),
            "text": str(item.get("price_text") or ""),
        }
        while len(target.known_prices) > KNOWN_PRICES_LIMIT:
            target.known_prices.pop(next(iter(target.known_prices)))

    @staticmethod
    def _detect_price_drop(
        old_price: dict[str, Any] | None,
        new_item: dict[str, Any],
        min_drop_percent: float,
    ) -> float | None:
        if not isinstance(old_price, dict):
            return None
        new_amt = new_item.get("price_amount")
        new_cur = canonical_currency(str(new_item.get("price_currency", "") or ""))
        if new_amt is None or not new_cur:
            return None
        try:
            new_famt = float(new_amt)
            old_famt = float(old_price.get("amount") or 0.0)
        except (TypeError, ValueError):
            return None
        if new_famt <= 0 or old_famt <= 0:
            return None

        old_cur = canonical_currency(str(old_price.get("currency", "") or ""))
        if old_cur and old_cur == new_cur:
            old_val, new_val = old_famt, new_famt
        else:
            old_div = old_price.get("divine")
            new_div = new_item.get("divine_value")
            if not isinstance(old_div, (int, float)) or not isinstance(new_div, (int, float)):
                return None
            old_val, new_val = float(old_div), float(new_div)
            if old_val <= 0 or new_val <= 0:
                return None

        if new_val >= old_val:
            return None
        drop_pct = ((old_val - new_val) / old_val) * 100.0
        if drop_pct + 1e-6 >= max(1.0, float(min_drop_percent)):
            return round(drop_pct, 1)
        return None

    async def poll_target(
        self,
        target_key: str,
        *,
        ctx: LeagueContext | None = None,
        source_mode: str = "poll",
        refresh_recent: bool = False,
    ) -> str:
        """Poll one target account once. Returns ``query_id`` on success else ``""``."""
        if ctx is None:
            ctx = await self.refresh_league()

        scoped_league = ctx.scoped_league_key
        async with self._target_lock(target_key):
            async with self._state_lock:
                target = self.targets.get(target_key)
                if target is None:
                    return ""
                account_name = target.account
                league_changed = bool(
                    target.league_name
                    and target.league_name not in {scoped_league, ctx.league}
                )
                baseline_ready = target.baseline_ready and not league_changed
                seen_set = set() if league_changed else set(target.seen_ids)

            allow_anon = (ctx.region != "cn") and (
                not self._bool_cfg("require_user_session", True)
            )
            query_id = ""
            item_ids: list[str] = []
            total_count = 0
            session_id = ""
            search_ok = False
            league_retried = False
            max_attempts = max(2, min(5, len(self._valid_session_pool()) + 1))
            for _attempt in range(max_attempts + 1):
                session_id = self._active_session_id()
                if not session_id and not allow_anon:
                    await self._record_target_error(
                        target_key,
                        "尚无可用的 POESESSID，请私聊机器人发送 /市集会话 <POESESSID> 绑定后再轮询。",
                    )
                    return ""
                try:
                    query_id, item_ids, total_count = (
                        await self.client.search_account_listings(
                            ctx.league,
                            account_name,
                            session_id=session_id,
                            allow_anonymous_fallback=allow_anon,
                        )
                    )
                    search_ok = True
                    break
                except SessionAuthError as exc:
                    if session_id:
                        self._mark_session_invalid(session_id, str(exc))
                        if self._valid_session_pool():
                            continue
                    await self._record_target_error(target_key, str(exc))
                    return ""
                except RateLimitHitError as exc:
                    await self._record_target_error(target_key, str(exc))
                    return ""
                except TradeApiError as exc:
                    if (
                        not league_retried
                        and exc.status_code == 400
                        and "invalid query" in str(exc).casefold()
                    ):
                        league_retried = True
                        try:
                            fresh_ctx = await self.refresh_league(force=True)
                        except TradeApiError:
                            fresh_ctx = None
                        if fresh_ctx is not None and fresh_ctx.league != ctx.league:
                            LOGGER.warning(
                                "赛季 %s 返回 Invalid query，已自动切换至官网当前赛季 %s 并重试。",
                                ctx.league,
                                fresh_ctx.league,
                            )
                            ctx = fresh_ctx
                            scoped_league = ctx.scoped_league_key
                            async with self._state_lock:
                                target_ref = self.targets.get(target_key)
                                if target_ref is None:
                                    return ""
                                league_changed = bool(
                                    target_ref.league_name
                                    and target_ref.league_name not in {scoped_league, ctx.league}
                                )
                                baseline_ready = target_ref.baseline_ready and not league_changed
                                seen_set = set() if league_changed else set(target_ref.seen_ids)
                            continue
                        hint = (
                            f"赛季「{ctx.league}」查询被拒绝（Invalid query，可能赛季已结束/换季维护），"
                            "请确认插件设置中 league_override 留空并在系统页刷新赛季"
                        )
                        await self._record_target_error(target_key, hint)
                        return ""
                    await self._record_target_error(target_key, str(exc))
                    return ""
            if not search_ok:
                return ""

            if not baseline_ready:
                # Establish baseline silently, also fetch top few items so /市集最近 works immediately.
                sample_entries: list[dict[str, Any]] = []
                if item_ids and query_id:
                    for _attempt in range(max_attempts):
                        try:
                            sample_entries = await self.client.fetch_listings(
                                query_id,
                                item_ids[:6],
                                session_id=session_id,
                                max_items=6,
                                allow_anonymous_fallback=allow_anon,
                            )
                            break
                        except SessionAuthError as exc:
                            if session_id:
                                self._mark_session_invalid(session_id, str(exc))
                                next_sid = self._active_session_id()
                                if next_sid:
                                    session_id = next_sid
                                    continue
                            sample_entries = []
                            break
                        except TradeApiError:
                            sample_entries = []
                            break
                await self._commit_baseline(
                    target_key=target_key,
                    ctx=ctx,
                    query_id=query_id,
                    item_ids=item_ids,
                    sample_entries=sample_entries,
                    total_count=total_count,
                )
                return query_id

            price_drop_enabled = self._bool_cfg("price_drop_alert_enabled", True)
            unseen_ids = [item_id for item_id in item_ids if item_id not in seen_set]
            if not unseen_ids:
                now_mono = time.monotonic()
                due_price_check = (
                    price_drop_enabled
                    and bool(item_ids)
                    and bool(query_id)
                    and (
                        refresh_recent
                        or (
                            now_mono - self._last_price_check_at.get(target_key, 0.0)
                            >= PRICE_DROP_CHECK_INTERVAL_SECONDS
                        )
                    )
                )
                if (refresh_recent or due_price_check) and item_ids and query_id:
                    fetch_count = 10 if due_price_check else 6
                    refreshed_entries: list[dict[str, Any]] = []
                    refreshed_ok = False
                    for _attempt in range(max_attempts):
                        try:
                            refreshed_entries = await self.client.fetch_listings(
                                query_id,
                                item_ids[:fetch_count],
                                session_id=session_id,
                                max_items=fetch_count,
                                allow_anonymous_fallback=allow_anon,
                            )
                            refreshed_ok = True
                            break
                        except SessionAuthError as exc:
                            if session_id:
                                self._mark_session_invalid(session_id, str(exc))
                                next_sid = self._active_session_id()
                                if next_sid:
                                    session_id = next_sid
                                    continue
                            break
                        except TradeApiError:
                            break
                    if refreshed_ok:
                        self._last_price_check_at[target_key] = now_mono
                    if refreshed_entries:
                        await self._process_seen_price_updates(
                            target_key=target_key,
                            ctx=ctx,
                            query_id=query_id,
                            raw_entries=refreshed_entries,
                            detect_drops=price_drop_enabled,
                            replace_recent=refresh_recent,
                            all_current_ids=item_ids,
                            total_count=total_count,
                        )
                        return query_id
                await self._record_target_checked(
                    target_key,
                    scoped_league=scoped_league,
                    query_id=query_id,
                    has_items=bool(item_ids),
                    all_current_ids=item_ids,
                    total_count=total_count,
                    ctx=ctx,
                )
                return query_id

            # Piggyback top seen items into remaining slots of the first 10-item fetch batch for free!
            fetch_ids = list(unseen_ids[:MAX_NEW_FETCH_PER_CYCLE])
            if price_drop_enabled and len(fetch_ids) < 10:
                free_slots = 10 - len(fetch_ids)
                piggyback = [i for i in item_ids[:10] if i in seen_set][:free_slots]
                fetch_ids.extend(piggyback)

            raw_entries: list[dict[str, Any]] = []
            fetch_ok = False
            for _attempt in range(max_attempts):
                try:
                    raw_entries = await self.client.fetch_listings(
                        query_id,
                        fetch_ids,
                        session_id=session_id,
                        max_items=len(fetch_ids),
                        allow_anonymous_fallback=allow_anon,
                    )
                    fetch_ok = True
                    break
                except SessionAuthError as exc:
                    if session_id:
                        self._mark_session_invalid(session_id, str(exc))
                        next_sid = self._active_session_id()
                        if next_sid:
                            session_id = next_sid
                            continue
                    await self._record_target_error(target_key, str(exc))
                    return query_id
                except TradeApiError as exc:
                    await self._record_target_error(target_key, str(exc))
                    return query_id
            if not fetch_ok:
                return query_id

            if price_drop_enabled and len(fetch_ids) > len(unseen_ids[:MAX_NEW_FETCH_PER_CYCLE]):
                self._last_price_check_at[target_key] = time.monotonic()

            await self._commit_and_notify(
                target_key=target_key,
                ctx=ctx,
                query_id=query_id,
                all_current_ids=item_ids,
                raw_new_entries=raw_entries,
                source_mode=source_mode,
                total_count=total_count,
            )
            return query_id

    def _detect_disappearances_locked(
        self,
        *,
        target: WatchTarget,
        all_current_ids: list[str] | None,
        total_count: int,
        newly_fetched_items: list[dict[str, Any]],
        now_iso: str,
    ) -> list[dict[str, Any]]:
        """Infer likely sold / relisted / delisted items with 4-layer anti-false-positive guards.

        Must be called while holding ``self._state_lock``.
        Returns newly confirmed ``sale_status == 'sold'`` items.
        """
        if all_current_ids is None or not target.baseline_ready:
            return []

        current_set = set(all_current_ids)
        active_ids = {
            str(it.get("id") or "")
            for it in target.recent_listings
            if isinstance(it, dict) and it.get("id")
        }
        # Reset streaks for items still visible, and prune obsolete IDs.
        for iid in list(target.missing_streaks.keys()):
            if iid in current_set or iid not in active_ids:
                target.missing_streaks.pop(iid, None)
                self._first_missing_at.pop((target.key, iid), None)

        # Guard 1: Truncation protection — GGG returns at most 100 IDs per search.
        effective_total = max(int(total_count or 0), len(all_current_ids))
        if (
            effective_total > len(all_current_ids)
            or len(all_current_ids) >= GGG_SEARCH_TRUNCATION_LIMIT
        ):
            return []

        if not target.recent_listings:
            return []

        # Guard 2: 2-poll consecutive disappearance confirmation.
        confirmed_items: list[dict[str, Any]] = []
        for item in target.recent_listings:
            if not isinstance(item, dict):
                continue
            iid = str(item.get("id") or "")
            if not iid or iid in current_set:
                continue
            streak = int(target.missing_streaks.get(iid, 0)) + 1
            target.missing_streaks[iid] = streak
            if (target.key, iid) not in self._first_missing_at:
                self._first_missing_at[(target.key, iid)] = now_iso
            if streak >= MISSING_CONFIRM_POLLS:
                confirmed_items.append(item)

        if not confirmed_items:
            return []

        # Guard 3: Bulk delist / offline stash protection.
        active_pool = len(target.recent_listings)
        is_bulk_delist = (len(confirmed_items) >= BULK_DELIST_COUNT) or (
            active_pool >= 4
            and (len(confirmed_items) / float(active_pool)) > BULK_DELIST_RATIO
        )

        # Guard 4: Relist / reprice matching against newly listed & active items.
        relist_candidates = list(newly_fetched_items) + [
            it
            for it in target.recent_listings
            if isinstance(it, dict) and str(it.get("id") or "") in current_set
        ]

        confirmed_ids: set[str] = set()
        recorded_gone: list[dict[str, Any]] = []
        newly_sold: list[dict[str, Any]] = []

        for item in confirmed_items:
            iid = str(item.get("id") or "")
            confirmed_ids.add(iid)
            gone_at = self._first_missing_at.pop((target.key, iid), now_iso)
            target.missing_streaks.pop(iid, None)
            dur_secs = compute_listing_duration_seconds(item.get("indexed"), gone_at)

            entry = dict(item)
            entry["sold_at"] = gone_at
            entry["duration_seconds"] = dur_secs
            entry["duration_text"] = format_duration_zh(dur_secs)

            if is_bulk_delist:
                entry["sale_status"] = "delisted"
                entry["sale_confidence"] = "low"
            else:
                relist_match = is_likely_relist(item, relist_candidates)
                if relist_match is not None:
                    entry["sale_status"] = "relisted"
                    entry["sale_confidence"] = "medium"
                    entry["relist_price_text"] = str(relist_match.get("price_text") or "")
                    entry["relist_id"] = str(relist_match.get("id") or "")
                else:
                    entry["sale_status"] = "sold"
                    method_str = str(item.get("method") or "")
                    is_instant = (
                        "直购" in method_str
                        or "securable" in method_str.casefold()
                        or "merchant" in method_str.casefold()
                    )
                    entry["sale_confidence"] = "high" if is_instant else "medium"
                    target.total_sold = int(target.total_sold or 0) + 1
                    newly_sold.append(entry)

            recorded_gone.append(entry)

        target.recent_listings = [
            it
            for it in target.recent_listings
            if str(it.get("id") or "") not in confirmed_ids
        ]
        existing_sold = [
            it
            for it in target.sold_listings
            if isinstance(it, dict) and str(it.get("id") or "") not in confirmed_ids
        ]
        target.sold_listings = (recorded_gone + existing_sold)[:SOLD_HISTORY_LIMIT]
        return newly_sold

    async def _maybe_dispatch_fast_sell(
        self,
        *,
        target_key: str,
        target_snapshot: WatchTarget,
        subs_snapshot: list[ChatSubscription],
        newly_sold: list[dict[str, Any]],
        ctx: LeagueContext | None,
    ) -> None:
        """Optionally push QQ alert when a high-value item sells quickly."""
        if not newly_sold or not subs_snapshot or ctx is None:
            return
        if not self._bool_cfg("fast_sell_alert_enabled", False):
            return
        min_div = self._float_cfg("fast_sell_min_divine", 10.0)
        max_secs = self._int_cfg("fast_sell_max_minutes", 120, 5, 1440) * 60
        fast_items = [
            it
            for it in newly_sold
            if it.get("sale_status") == "sold"
            and isinstance(it.get("duration_seconds"), int)
            and it["duration_seconds"] <= max_secs
            and listing_meets_threshold(it, min_div, "divine", ctx.rates)
        ]
        if fast_items:
            await self._dispatch_notifications(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                items=fast_items,
                ctx=ctx,
                source_mode="fast_sell",
            )

    async def _record_target_error(self, target_key: str, message: str) -> None:
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        async with self._state_lock:
            target = self.targets.get(target_key)
            if target is None:
                return
            target.last_checked_at = now_iso
            target.last_error = message[:240]
            await self._persist_state()

    async def _record_target_checked(
        self,
        target_key: str,
        *,
        scoped_league: str,
        query_id: str,
        has_items: bool = True,
        all_current_ids: list[str] | None = None,
        total_count: int = 0,
        ctx: LeagueContext | None = None,
    ) -> None:
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        newly_sold: list[dict[str, Any]] = []
        target_snapshot: WatchTarget | None = None
        subs_snapshot: list[ChatSubscription] = []
        async with self._state_lock:
            target = self.targets.get(target_key)
            if target is None:
                return
            target.league_name = scoped_league
            if query_id:
                target.last_query_id = query_id
            target.last_checked_at = now_iso
            target.last_error = None
            if all_current_ids is not None:
                target.market_total = max(int(total_count or 0), len(all_current_ids))
            newly_sold = self._detect_disappearances_locked(
                target=target,
                all_current_ids=all_current_ids,
                total_count=total_count,
                newly_fetched_items=[],
                now_iso=now_iso,
            )
            if has_items:
                target.empty_streak = 0
            else:
                target.empty_streak = min(999, int(target.empty_streak or 0) + 1)
                if target.empty_streak >= COLD_STREAK_THRESHOLD:
                    target.recent_listings = []
            if newly_sold:
                target_snapshot = copy.deepcopy(target)
                subs_snapshot = [
                    copy.deepcopy(sub)
                    for sub in self.subscriptions.values()
                    if sub.matches_target(target)
                ]
            await self._persist_state()
        if newly_sold and target_snapshot is not None:
            await self._maybe_dispatch_fast_sell(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                newly_sold=newly_sold,
                ctx=ctx,
            )

    async def _process_seen_price_updates(
        self,
        *,
        target_key: str,
        ctx: LeagueContext,
        query_id: str,
        raw_entries: list[dict[str, Any]],
        detect_drops: bool = True,
        replace_recent: bool = False,
        all_current_ids: list[str] | None = None,
        total_count: int = 0,
    ) -> None:
        """Refresh seen listings' prices and fire price-drop notifications when triggered."""
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        max_mods = self._int_cfg("max_mods_per_item", 4, 0, 12)
        min_drop_pct = self._int_cfg("price_drop_min_percent", 15, 1, 90)
        dropped_items: list[dict[str, Any]] = []
        newly_sold: list[dict[str, Any]] = []

        async with self._state_lock:
            target = self.targets.get(target_key)
            if target is None:
                return
            target.league_name = ctx.scoped_league_key
            if query_id:
                target.last_query_id = query_id
            target.last_checked_at = now_iso
            target.last_error = None
            target.empty_streak = 0
            if all_current_ids is not None:
                target.market_total = max(int(total_count or 0), len(all_current_ids))

            normalized: list[dict[str, Any]] = []
            for entry in raw_entries:
                norm = normalize_fetched_listing(
                    entry,
                    target=target,
                    league=ctx.league,
                    query_id=query_id,
                    rates=ctx.rates,
                    max_mods=max_mods,
                    region=ctx.region,
                )
                if norm is None:
                    continue
                item_id = norm["id"]
                if detect_drops and item_id in target.known_prices:
                    old_price = target.known_prices.get(item_id)
                    drop_pct = self._detect_price_drop(old_price, norm, min_drop_pct)
                    if drop_pct is not None and isinstance(old_price, dict):
                        norm["price_dropped"] = True
                        norm["old_price_text"] = str(old_price.get("text") or "")
                        norm["price_drop_pct"] = drop_pct
                        dropped_items.append(norm)
                self._record_known_price(target, norm)
                normalized.append(norm)

            if normalized:
                by_id = {n["id"]: n for n in normalized}
                # Preserve existing price_dropped badge if item price stayed unchanged since drop
                old_by_id = {
                    str(old.get("id", "")): old
                    for old in target.recent_listings
                    if isinstance(old, dict) and old.get("id")
                }
                for item in normalized:
                    prev = old_by_id.get(item["id"])
                    if (
                        prev
                        and prev.get("price_dropped")
                        and not item.get("price_dropped")
                        and prev.get("price_amount") == item.get("price_amount")
                        and prev.get("price_currency") == item.get("price_currency")
                    ):
                        item["price_dropped"] = True
                        item["old_price_text"] = prev.get("old_price_text", "")
                        item["price_drop_pct"] = prev.get("price_drop_pct")

                if replace_recent:
                    norm_ids = set(by_id.keys())
                    tail = [
                        old
                        for old in target.recent_listings
                        if old.get("id") not in norm_ids
                    ]
                    target.recent_listings = (normalized + tail)[:RECENT_LISTINGS_LIMIT]
                else:
                    updated_recent = [
                        by_id.get(old.get("id", ""), old)
                        for old in target.recent_listings
                    ]
                    existing_recent_ids = {x.get("id") for x in updated_recent}
                    extras = [n for n in dropped_items if n["id"] not in existing_recent_ids]
                    target.recent_listings = (extras + updated_recent)[:RECENT_LISTINGS_LIMIT]

            newly_sold = self._detect_disappearances_locked(
                target=target,
                all_current_ids=all_current_ids,
                total_count=total_count,
                newly_fetched_items=[],
                now_iso=now_iso,
            )

            target_snapshot = copy.deepcopy(target)
            subs_snapshot = [
                copy.deepcopy(sub)
                for sub in self.subscriptions.values()
                if sub.matches_target(target)
            ]
            await self._persist_state()

        if dropped_items and subs_snapshot:
            await self._dispatch_notifications(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                items=dropped_items,
                ctx=ctx,
                source_mode="price_drop",
            )
        if newly_sold and subs_snapshot:
            await self._maybe_dispatch_fast_sell(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                newly_sold=newly_sold,
                ctx=ctx,
            )

    async def _refresh_recent_cache(
        self,
        *,
        target_key: str,
        ctx: LeagueContext,
        query_id: str,
        raw_entries: list[dict[str, Any]],
    ) -> None:
        """Backward-compat wrapper for refreshing cached recent listings."""
        await self._process_seen_price_updates(
            target_key=target_key,
            ctx=ctx,
            query_id=query_id,
            raw_entries=raw_entries,
            detect_drops=False,
            replace_recent=True,
        )

    async def _commit_baseline(
        self,
        *,
        target_key: str,
        ctx: LeagueContext,
        query_id: str,
        item_ids: list[str],
        sample_entries: list[dict[str, Any]],
        total_count: int = 0,
    ) -> None:
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        max_mods = self._int_cfg("max_mods_per_item", 4, 0, 12)
        async with self._state_lock:
            target = self.targets.get(target_key)
            if target is None:
                return
            target.reset_for_league(ctx.scoped_league_key)
            target.seen_ids = list(dict.fromkeys(item_ids))[:SEEN_IDS_LIMIT]
            target.baseline_ready = True
            target.last_query_id = query_id
            target.last_checked_at = now_iso
            target.last_error = None
            target.market_total = max(int(total_count or 0), len(item_ids))
            target.empty_streak = 0 if item_ids else 1
            normalized_samples = [
                item
                for entry in sample_entries
                if (
                    item := normalize_fetched_listing(
                        entry,
                        target=target,
                        league=ctx.league,
                        query_id=query_id,
                        rates=ctx.rates,
                        max_mods=max_mods,
                        region=ctx.region,
                    )
                )
                is not None
            ]
            target.recent_listings = normalized_samples[:RECENT_LISTINGS_LIMIT]
            for sample in normalized_samples:
                self._record_known_price(target, sample)
            if normalized_samples:
                target.last_listing_at = normalized_samples[0].get("indexed") or now_iso
            await self._persist_state()
        LOGGER.info(
            "已为 %s 建立%s市集基线（当前在售 %d 件），后续新上架将推送通知。",
            target_key,
            region_label(ctx.region),
            len(item_ids),
        )

    async def _commit_and_notify(
        self,
        *,
        target_key: str,
        ctx: LeagueContext,
        query_id: str,
        all_current_ids: list[str],
        raw_new_entries: list[dict[str, Any]],
        source_mode: str,
        total_count: int = 0,
    ) -> None:
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        max_mods = self._int_cfg("max_mods_per_item", 4, 0, 12)
        league = ctx.league
        rates = ctx.rates
        region = ctx.region
        scoped_league = ctx.scoped_league_key

        async with self._state_lock:
            target = self.targets.get(target_key)
            if target is None:
                return
            if target.league_name and target.league_name not in {scoped_league, league}:
                target.reset_for_league(scoped_league)
            target.league_name = scoped_league
            if query_id:
                target.last_query_id = query_id
            target.last_checked_at = now_iso
            target.last_error = None
            if source_mode != "live":
                target.market_total = max(int(total_count or 0), len(all_current_ids))
            if all_current_ids or raw_new_entries:
                target.empty_streak = 0
            else:
                target.empty_streak = min(999, int(target.empty_streak or 0) + 1)

            existing_seen = set(target.seen_ids)
            price_drop_enabled = self._bool_cfg("price_drop_alert_enabled", True)
            min_drop_pct = self._int_cfg("price_drop_min_percent", 15, 1, 90)
            normalized_new: list[dict[str, Any]] = []
            dropped_seen: list[dict[str, Any]] = []
            updated_seen_by_id: dict[str, dict[str, Any]] = {}
            for entry in raw_new_entries:
                norm = normalize_fetched_listing(
                    entry,
                    target=target,
                    league=league,
                    query_id=query_id,
                    rates=rates,
                    max_mods=max_mods,
                    region=region,
                )
                if norm is None:
                    continue
                item_id = norm["id"]
                if item_id not in existing_seen:
                    normalized_new.append(norm)
                    existing_seen.add(item_id)
                else:
                    if price_drop_enabled and item_id in target.known_prices:
                        old_price = target.known_prices.get(item_id)
                        drop_pct = self._detect_price_drop(old_price, norm, min_drop_pct)
                        if drop_pct is not None and isinstance(old_price, dict):
                            norm["price_dropped"] = True
                            norm["old_price_text"] = str(old_price.get("text") or "")
                            norm["price_drop_pct"] = drop_pct
                            dropped_seen.append(norm)
                    updated_seen_by_id[item_id] = norm
                self._record_known_price(target, norm)

            merged_seen = list(
                dict.fromkeys(
                    [n["id"] for n in normalized_new]
                    + all_current_ids
                    + target.seen_ids
                )
            )[:SEEN_IDS_LIMIT]
            target.seen_ids = merged_seen
            target.baseline_ready = True

            newly_sold: list[dict[str, Any]] = []
            if source_mode != "live":
                newly_sold = self._detect_disappearances_locked(
                    target=target,
                    all_current_ids=all_current_ids,
                    total_count=total_count,
                    newly_fetched_items=normalized_new,
                    now_iso=now_iso,
                )

            if normalized_new or updated_seen_by_id:
                new_ids_set = {n["id"] for n in normalized_new}
                refreshed_old = [
                    updated_seen_by_id.get(old.get("id", ""), old)
                    for old in target.recent_listings
                    if old.get("id") not in new_ids_set
                ]
                target.recent_listings = (normalized_new + refreshed_old)[:RECENT_LISTINGS_LIMIT]
                if normalized_new:
                    target.last_listing_at = normalized_new[0].get("indexed") or now_iso

            target_snapshot = copy.deepcopy(target)
            subs_snapshot = [
                copy.deepcopy(sub)
                for sub in self.subscriptions.values()
                if sub.matches_target(target)
            ]
            await self._persist_state()

        if subs_snapshot and normalized_new:
            await self._dispatch_notifications(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                items=normalized_new,
                ctx=ctx,
                source_mode=source_mode,
            )
        if subs_snapshot and dropped_seen:
            await self._dispatch_notifications(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                items=dropped_seen,
                ctx=ctx,
                source_mode="price_drop",
            )
        if subs_snapshot and newly_sold:
            await self._maybe_dispatch_fast_sell(
                target_key=target_key,
                target_snapshot=target_snapshot,
                subs_snapshot=subs_snapshot,
                newly_sold=newly_sold,
                ctx=ctx,
            )

    async def _dispatch_notifications(
        self,
        *,
        target_key: str,
        target_snapshot: WatchTarget,
        subs_snapshot: list[ChatSubscription],
        items: list[dict[str, Any]],
        ctx: LeagueContext,
        source_mode: str,
    ) -> None:
        """Apply price filters, render PNG card, and send notifications to matched chats."""
        if not items or not subs_snapshot:
            return
        league = ctx.league
        rates = ctx.rates
        region = ctx.region
        max_mods = self._int_cfg("max_mods_per_item", 4, 0, 12)

        # Apply target-level & global default price filters first.
        global_min_div = self._float_cfg("default_min_price_divine", 0.0)
        sniper_keywords = (
            list(self._get_sniper_keywords())
            if callable(self._get_sniper_keywords)
            else []
        )
        target_filtered: list[dict[str, Any]] = []
        for item in items:
            if listing_meets_threshold(
                item,
                target_snapshot.min_price_amount,
                target_snapshot.min_price_currency,
                rates,
            ) and listing_meets_threshold(item, global_min_div, "divine", rates):
                enriched_item = dict(item)
                hits = match_sniper_keywords(enriched_item, sniper_keywords)
                if hits:
                    enriched_item["sniper_hits"] = hits
                target_filtered.append(enriched_item)
        if not target_filtered:
            return

        max_details = self._int_cfg("max_details_per_notice", 4, 1, 10)
        show_mods = self._bool_cfg("show_item_mods", True)
        send_images = self._bool_cfg("send_item_images", True)
        card_enabled = self._bool_cfg("card_image_enabled", True)
        font_path = self._str_cfg("card_font_path", "")
        proxy_url = self._str_cfg("proxy_url", "")

        icons_by_url: dict[str, bytes] = {}
        resolved_font = ""
        if card_enabled:
            resolved_font = (
                await ensure_cjk_font_available(
                    custom_path=font_path, proxy_url=proxy_url
                )
                or ""
            )
            icon_urls_all = [
                str(item["icon"])
                for item in target_filtered
                if item.get("icon")
            ]
            download_icons = getattr(self.client, "download_icons", None)
            if resolved_font and icon_urls_all and callable(download_icons):
                try:
                    icons_by_url = await download_icons(icon_urls_all)
                except Exception:
                    icons_by_url = {}

        delivered_any = False
        for sub in subs_snapshot:
            chat_items = [
                item
                for item in target_filtered
                if listing_meets_threshold(
                    item,
                    sub.min_price_amount,
                    sub.min_price_currency,
                    rates,
                    include_unpriced=sub.include_unpriced,
                )
            ]
            if not chat_items:
                continue

            visible_items = chat_items[:max_details]
            hidden_count = max(0, len(chat_items) - len(visible_items))
            fallback_text = format_listing_notification(
                target_snapshot,
                chat_items,
                source_mode=source_mode,
                max_details=max_details,
                show_mods=show_mods,
                max_mods=max_mods,
            )

            card_png: bytes | None = None
            srv_lbl = region_label(region)
            all_chat_hits = list(
                dict.fromkeys(
                    h
                    for it in chat_items
                    for h in (it.get("sniper_hits") or [])
                )
            )
            if card_enabled and resolved_font:
                if source_mode == "price_drop":
                    mode_label = "狙击·降价" if all_chat_hits else "降价捡漏"
                    subtitle = f"{srv_lbl} · 赛季：{league}  ·  降价提醒 {len(chat_items)} 件物品"
                elif source_mode == "fast_sell":
                    mode_label = "爆款秒卖"
                    subtitle = f"{srv_lbl} · 赛季：{league}  ·  疑似快速售出 {len(chat_items)} 件"
                else:
                    mode_label = (
                        "狙击命中"
                        if all_chat_hits
                        else ("实时推送" if source_mode == "live" else "自动轮询")
                    )
                    subtitle = f"{srv_lbl} · 赛季：{league}  ·  新上架 {len(chat_items)} 件物品"
                try:
                    card_png = await asyncio.to_thread(
                        render_market_card_png,
                        title=target_snapshot.display_name,
                        subtitle=subtitle,
                        group_name=target_snapshot.group,
                        mode_badge=mode_label,
                        listings=visible_items,
                        icons_by_url=icons_by_url,
                        show_mods=show_mods,
                        max_mods=max_mods,
                        hidden_count=hidden_count,
                        font_path=resolved_font,
                        server_label=srv_lbl,
                    )
                except Exception:
                    LOGGER.exception("渲染市集卡片图片失败，自动回退纯文字。")
                    card_png = None

            if card_png:
                trade_url = build_trade_search_url(
                    str(visible_items[0].get("league") or league),
                    str(visible_items[0].get("query_id") or target_snapshot.last_query_id),
                    region=str(visible_items[0].get("region") or region),
                )
                cap_parts: list[str] = []
                if all_chat_hits:
                    cap_parts.append(f"🎯 狙击命中：{' / '.join(all_chat_hits[:5])}")
                if trade_url:
                    cap_parts.append(f"🔗 市集直达：{trade_url}")
                caption = "\n".join(cap_parts)
                send_text = caption or fallback_text
                image_urls: list[str] = []
            else:
                send_text = fallback_text
                image_urls = (
                    [
                        str(item["icon"])
                        for item in visible_items
                        if item.get("icon")
                    ]
                    if send_images
                    else []
                )

            try:
                ok = await self._send_notice(
                    sub.umo, send_text, image_urls, card_png, fallback_text
                )
                if ok:
                    delivered_any = True
            except Exception:
                LOGGER.exception("推送市集上架通知失败（会话：%s）", sub.umo)

        if delivered_any:
            async with self._state_lock:
                target = self.targets.get(target_key)
                if target is not None:
                    target.total_notified += len(target_filtered)
                    await self._persist_state()
