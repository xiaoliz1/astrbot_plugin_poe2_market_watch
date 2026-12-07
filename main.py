"""AstrBot plugin: monitor multiple PoE2 players/streamers' Trade2 market listings."""

from __future__ import annotations

import asyncio
import base64
import copy
import logging
from typing import Any

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, register

from .card_renderer import ensure_cjk_font_available, render_market_card_png
from .formatter import (
    format_recent_listings,
    format_status_panel,
    format_subscription_summary,
    format_target_list,
)
from .localization import (
    format_threshold_zh,
    parse_price_threshold,
)
from .models import (
    DEFAULT_GROUP,
    ChatSubscription,
    WatchTarget,
    clean_account_name,
    normalize_account_key,
    normalize_fetched_listing,
    parse_bulk_targets,
    parse_target_line,
)
from .monitor import MarketMonitorEngine
from .poe2_client import (
    Poe2TradeClient,
    TradeApiError,
    build_trade_search_url,
    normalize_region,
    region_label,
)
from .rate_limiter import TradeRateLimiter
from .web_server import MarketWatchWebServer

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch")

KV_TARGETS_KEY = "market_watch_targets"
KV_SUBSCRIPTIONS_KEY = "market_watch_subscriptions"
KV_RUNTIME_SESSION_KEY = "market_watch_runtime_session"


@register(
    "astrbot_plugin_poe2_market_watch",
    "xiaoliz1",
    "PoE2 主播市集监控",
    "1.5.0",
)
class Poe2MarketWatchPlugin(Star):
    """Monitor many PoE2 sellers' new market listings and push QQ notifications."""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self._state_lock = asyncio.Lock()
        self._state_loaded = False
        self._targets: dict[str, WatchTarget] = {}
        self._subscriptions: dict[str, ChatSubscription] = {}

        self._rate_limiter = TradeRateLimiter()
        self._client = Poe2TradeClient(
            rate_limiter=self._rate_limiter,
            user_agent=str(
                config.get("user_agent", "AstrBotPoE2MarketWatch/1.4.0") or ""
            ),
            proxy_url=str(config.get("proxy_url", "") or ""),
            region=normalize_region(config.get("server_region", "international")),
        )
        self._engine = MarketMonitorEngine(
            client=self._client,
            get_config=self._get_config,
            send_notice=self._send_notice_to_chat,
            persist_state=self._save_state_locked,
            state_lock=self._state_lock,
            targets=self._targets,
            subscriptions=self._subscriptions,
        )
        self._web_server = MarketWatchWebServer(self)
        self._boot_task: asyncio.Task[None] | None = asyncio.create_task(
            self._bootstrap()
        )

    def _get_config(self, key: str, default: Any = None) -> Any:
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    async def _bootstrap(self) -> None:
        await self._ensure_state_loaded()
        self._engine.start()
        await self._web_server.start()

    async def terminate(self) -> None:
        """Gracefully stop background tasks, WebUI server, and aiohttp sessions."""
        if self._boot_task and not self._boot_task.done():
            self._boot_task.cancel()
            await asyncio.gather(self._boot_task, return_exceptions=True)
        await self._web_server.stop()
        await self._engine.stop()
        await self._client.close()

    async def _ensure_state_loaded(self) -> None:
        if self._state_loaded:
            return
        async with self._state_lock:
            if self._state_loaded:
                return
            try:
                saved_targets = await self.get_kv_data(KV_TARGETS_KEY, {})
                if isinstance(saved_targets, dict):
                    for raw_val in saved_targets.values():
                        target = WatchTarget.from_dict(raw_val)
                        if target is not None:
                            self._targets[target.key] = target

                saved_subs = await self.get_kv_data(KV_SUBSCRIPTIONS_KEY, {})
                if isinstance(saved_subs, dict):
                    for raw_sub in saved_subs.values():
                        sub = ChatSubscription.from_dict(raw_sub)
                        if sub is not None:
                            self._subscriptions[sub.umo] = sub

                saved_sid = await self.get_kv_data(KV_RUNTIME_SESSION_KEY, "")
                if isinstance(saved_sid, str) and saved_sid.strip():
                    self._engine.set_runtime_session_id(saved_sid)

                changed = self._merge_preset_targets_locked()
                if changed:
                    await self._save_state_locked()
            except Exception:
                LOGGER.exception("读取 PoE2 市集监控持久化数据失败")
            finally:
                self._state_loaded = True

    def _merge_preset_targets_locked(self) -> bool:
        """Merge WebUI ``preset_targets`` into ``self._targets`` without wiping baselines."""
        preset_text = str(self._get_config("preset_targets", "") or "")
        if not preset_text.strip():
            return False
        parsed = parse_bulk_targets(preset_text, from_preset=True)
        changed = False
        for item in parsed:
            existing = self._targets.get(item.key)
            if existing is None:
                self._targets[item.key] = item
                changed = True
            elif existing.from_preset:
                if (
                    existing.alias != item.alias
                    or existing.group != item.group
                    or existing.live != item.live
                    or existing.min_price_amount != item.min_price_amount
                    or existing.min_price_currency != item.min_price_currency
                ):
                    existing.alias = item.alias
                    existing.group = item.group
                    existing.live = item.live
                    existing.min_price_amount = item.min_price_amount
                    existing.min_price_currency = item.min_price_currency
                    changed = True
        return changed

    async def _save_state_locked(self) -> bool:
        try:
            targets_payload = {k: t.to_dict() for k, t in self._targets.items()}
            subs_payload = {umo: s.to_dict() for umo, s in self._subscriptions.items()}
            await self.put_kv_data(KV_TARGETS_KEY, targets_payload)
            await self.put_kv_data(KV_SUBSCRIPTIONS_KEY, subs_payload)
        except Exception:
            LOGGER.exception("保存 PoE2 市集监控持久化数据失败")
            return False
        return True

    @staticmethod
    def _png_to_image_component(png_bytes: bytes) -> Any:
        from_bytes = getattr(Image, "fromBytes", None)
        if callable(from_bytes):
            return from_bytes(png_bytes)
        from_b64 = getattr(Image, "fromBase64", None)
        if callable(from_b64):
            return from_b64(base64.b64encode(png_bytes).decode("ascii"))
        raise RuntimeError("AstrBot Image component supports neither fromBytes nor fromBase64")

    def _card_image_enabled(self) -> bool:
        val = self._get_config("card_image_enabled", True)
        if isinstance(val, str):
            return val.strip().casefold() in {"1", "true", "yes", "on", "是"}
        return bool(val)

    async def _render_target_card(
        self,
        target: WatchTarget,
        listings: list[dict[str, Any]],
        *,
        limit: int,
        mode_badge: str,
        subtitle: str,
    ) -> tuple[bytes | None, str]:
        if not listings or not self._card_image_enabled():
            return None, ""
        visible = listings[: max(1, limit)]
        hidden = max(0, len(listings) - len(visible))
        raw_league = str(visible[0].get("league") or target.league_name or "")
        if ":" in raw_league and raw_league.split(":", 1)[0] in {"cn", "international"}:
            raw_league = raw_league.split(":", 1)[1]
        region = str(
            visible[0].get("region") or self._engine.configured_region()
        )
        trade_url = build_trade_search_url(
            raw_league,
            str(visible[0].get("query_id") or target.last_query_id or ""),
            region=region,
        )
        font_path = str(self._get_config("card_font_path", "") or "").strip()
        proxy_url = str(self._get_config("proxy_url", "") or "").strip()
        resolved_font = await ensure_cjk_font_available(
            custom_path=font_path, proxy_url=proxy_url
        )
        if not resolved_font:
            return None, trade_url

        icons_by_url: dict[str, bytes] = {}
        icon_urls = [str(item["icon"]) for item in visible if item.get("icon")]
        if icon_urls:
            try:
                icons_by_url = await self._client.download_icons(icon_urls)
            except Exception:
                icons_by_url = {}

        show_mods = bool(self._get_config("show_item_mods", True))
        try:
            max_mods = max(0, min(12, int(self._get_config("max_mods_per_item", 4) or 4)))
        except (TypeError, ValueError):
            max_mods = 4

        try:
            png_bytes = await asyncio.to_thread(
                render_market_card_png,
                title=target.display_name,
                subtitle=subtitle,
                group_name=target.group,
                mode_badge=mode_badge,
                listings=visible,
                icons_by_url=icons_by_url,
                show_mods=show_mods,
                max_mods=max_mods,
                hidden_count=hidden,
                font_path=resolved_font,
                server_label=region_label(region),
            )
        except Exception:
            LOGGER.exception("渲染市集查询卡片失败，自动回退纯文字。")
            return None, trade_url
        return png_bytes, trade_url

    async def _send_notice_to_chat(
        self,
        umo: str,
        text: str,
        image_urls: list[str],
        card_png: bytes | None = None,
        fallback_text: str = "",
    ) -> bool:
        """Send rendered card PNG or text + optional item icons to QQ via AstrBot."""
        fallback_plain = fallback_text or text
        text_components: list[Any] = [Plain(fallback_plain)] if fallback_plain else []
        components: list[Any] = []
        if card_png:
            try:
                components.append(self._png_to_image_component(card_png))
                if text:
                    components.append(Plain(f"\n{text}"))
            except Exception:
                LOGGER.exception("构造卡片图片组件失败，回退文字发送。")
                components = list(text_components)
        else:
            components = list(text_components)
            for url in image_urls:
                if url.startswith(("https://", "http://")):
                    components.append(Image.fromURL(url))
        if not components:
            return False
        try:
            sent = await self.context.send_message(umo, MessageChain(components))
            if not sent and text_components and len(components) > len(text_components):
                sent = await self.context.send_message(
                    umo, MessageChain(text_components)
                )
            return bool(sent)
        except Exception:
            if text_components and len(components) > len(text_components):
                try:
                    sent = await self.context.send_message(
                        umo, MessageChain(text_components)
                    )
                    if sent:
                        return True
                except Exception:
                    pass
            LOGGER.exception("发送市集上架通知到 %s 失败", umo)
            return False

    @staticmethod
    def _current_umo(event: AstrMessageEvent) -> str:
        return str(getattr(event, "unified_msg_origin", "") or "").strip()

    @staticmethod
    def _command_argument(event: AstrMessageEvent) -> str:
        try:
            raw = str(event.get_message_str() or "")
        except Exception:
            raw = str(getattr(event, "message_str", "") or "")
        stripped = raw.strip()
        if not stripped:
            return ""
        # Preserve newlines for bulk add commands!
        first_ws = -1
        for idx, ch in enumerate(stripped):
            if ch.isspace():
                first_ws = idx
                break
        if first_ws < 0:
            return ""
        return stripped[first_ws:].strip()

    def _can_manage(self, event: AstrMessageEvent) -> bool:
        admin_only = self._get_config("admin_only_manage", False)
        if isinstance(admin_only, str):
            admin_only = admin_only.strip().casefold() in {"1", "true", "yes", "on", "是"}
        if not admin_only:
            return True
        is_admin = getattr(event, "is_admin", None)
        if callable(is_admin):
            return bool(is_admin())
        return False

    def _find_target_locked(self, query: str) -> WatchTarget | None:
        """Resolve a target by account name or alias (case-insensitive)."""
        q = str(query or "").strip()
        if not q:
            return None
        key = normalize_account_key(q)
        if key in self._targets:
            return self._targets[key]
        q_fold = q.casefold()
        for target in self._targets.values():
            if target.alias and target.alias.casefold() == q_fold:
                return target
        # Partial prefix match fallback when unambiguous.
        matches = [
            target
            for target in self._targets.values()
            if target.account.casefold().startswith(q_fold)
            or (target.alias and target.alias.casefold().startswith(q_fold))
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    # ------------------------------------------------------------------
    # QQ Commands
    # ------------------------------------------------------------------

    @filter.command("市集帮助")
    async def cmd_help(self, event: AstrMessageEvent):
        """查看 PoE2 主播市集监控插件的全部指令与示例。"""
        yield event.plain_result(
            "🛒 PoE2 主播市集上架监控 — 使用说明\n"
            "监控任意国际服 PoE2 玩家/主播（账号#编号）的市集新上架记录，自动限流保护，支持多人轮询 + 可选 POESESSID 实时秒推。\n\n"
            "【管理监控名单】\n"
            "• /市集添加 <账号#编号> [别名] [分组] [最低价] [live]\n"
            "  示例：/市集添加 Fubgun#1234 Fubgun 热门主播 1d live\n"
            "• /市集批量添加 （换行后每行一条，支持 | 或逗号分隔）\n"
            "  示例：\n"
            "  /市集批量添加\n"
            "  Fubgun#1234 | Fubgun | 热门主播 | 1d | live\n"
            "  Ruetoo#5678 | 猫哥 | 热门主播 | 50e\n"
            "• /市集编辑 <账号或别名> [alias=新别名] [group=新分组] [min=1d/50e/0] [live=on/off] [on/off]\n"
            "• /市集删除 <账号或别名>\n"
            "• /市集列表 [分组名] ：按分组查看全部监控对象\n\n"
            "【群聊/私聊订阅与过滤】\n"
            "• /市集订阅 [全部 | 分组:分组名 | 账号或别名] [min=1d/50e/0]\n"
            "  示例：/市集订阅 全部 min=1d\n"
            "  示例：/市集订阅 分组:热门主播\n"
            "• /市集门槛 <价格如 1d / 50e / 20c / 0> ：快速调整本群最低推送价\n"
            "• /市集退订 [全部 | 分组:分组名 | 账号或别名]\n\n"
            "【查询与状态】\n"
            "• /商查 <别名或账号#编号> [数量] ：快捷实时查询任意玩家/主播市集上架（发卡片图）\n"
            "• /市集最近 <账号或别名> [数量] ：查看某主播最近上架物品\n"
            "• /市集立即检查 <账号或别名> ：手动拉取一次该账号上架\n"
            "• /市集会话 <POESESSID> ：仅限私聊，快速更新国服/国际服 POESESSID\n"
            "• /市集后台 ：查看内置 Web 管理后台状态与访问地址\n"
            "• /市集状态 ：查看区服、推送诊断、赛季、汇率、限流状态与本群订阅"
        )

    @filter.command("市集添加")
    async def cmd_add_target(self, event: AstrMessageEvent):
        """添加单个 PoE2 监控目标（账号#编号）。"""
        if not self._can_manage(event):
            yield event.plain_result("当前插件已开启仅管理员可修改监控名单。")
            return
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        target = parse_target_line(arg, from_preset=False)
        if target is None:
            yield event.plain_result(
                "格式：/市集添加 <账号#编号> [别名] [分组] [最低价如1d/50e] [live]\n"
                "示例：/市集添加 Fubgun#1234 Fubgun 热门主播 1d live"
            )
            return

        async with self._state_lock:
            existed = self._targets.get(target.key)
            if existed is not None:
                existed.alias = target.alias or existed.alias
                existed.group = target.group or existed.group
                existed.live = target.live
                existed.min_price_amount = target.min_price_amount
                existed.min_price_currency = target.min_price_currency
                existed.enabled = True
                existed.from_preset = False
                saved_target = copy.deepcopy(existed)
                action = "已更新"
            else:
                self._targets[target.key] = target
                saved_target = copy.deepcopy(target)
                action = "已添加"
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("保存失败，请稍后重试。")
            return
        self._engine.trigger_reconcile()

        mode = "⚡实时优先（无 POESESSID 时自动轮询）" if saved_target.live else "🔄免登录轮询"
        threshold = format_threshold_zh(
            saved_target.min_price_amount, saved_target.min_price_currency
        )
        hint = (
            ""
            if "#" in saved_target.account
            else "\n⚠ 提示：PoE2 国际服账号通常带有 #四位数字 后缀（如 Name#1234），若查不到物品请补充完整编号。"
        )
        yield event.plain_result(
            f"✅ {action}监控目标：{saved_target.display_name}\n"
            f"分组：{saved_target.group}｜模式：{mode}｜单人门槛：{threshold}\n"
            f"首次检查会静默建立基线，之后新上架会自动推送给已订阅群聊。{hint}"
        )

    @filter.command("市集批量添加")
    async def cmd_bulk_add(self, event: AstrMessageEvent):
        """多行批量导入大量主播/玩家账号。"""
        if not self._can_manage(event):
            yield event.plain_result("当前插件已开启仅管理员可修改监控名单。")
            return
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        parsed = parse_bulk_targets(arg, from_preset=False)
        if not parsed:
            yield event.plain_result(
                "请在指令后换行粘贴名单，每行一条，支持 | 或逗号分隔：\n"
                "/市集批量添加\n"
                "Fubgun#1234 | Fubgun | 热门主播 | 1d | live\n"
                "Ruetoo#5678 | 猫哥 | 热门主播 | 50e\n"
                "Ben#9999 | Ben | 竞速大佬"
            )
            return

        added = 0
        updated = 0
        async with self._state_lock:
            for item in parsed:
                existed = self._targets.get(item.key)
                if existed is None:
                    self._targets[item.key] = item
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
            total = len(self._targets)
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("批量保存失败，请稍后重试。")
            return
        self._engine.trigger_reconcile()
        yield event.plain_result(
            f"✅ 批量导入完成：新增 {added} 人，更新 {updated} 人，当前共监控 {total} 人。\n"
            "新账号将在下一轮错峰轮询中静默建立基线（受 GGG 限流自动保护，不撞封禁）。"
        )

    @filter.command("市集编辑")
    async def cmd_edit_target(self, event: AstrMessageEvent):
        """修改已监控目标的别名、分组、最低价、实时开关或启停状态。"""
        if not self._can_manage(event):
            yield event.plain_result("当前插件已开启仅管理员可修改监控名单。")
            return
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        parts = arg.split()
        if len(parts) < 2:
            yield event.plain_result(
                "格式：/市集编辑 <账号或别名> [alias=别名] [group=分组] [min=1d/50e/0] [live=on/off] [on/off]"
            )
            return

        query = parts[0]
        updates = parts[1:]
        async with self._state_lock:
            target = self._find_target_locked(query)
            if target is None:
                yield event.plain_result(f"未找到监控目标「{query}」，请先发送 /市集列表 查看。")
                return
            changed_notes: list[str] = []
            for token in updates:
                low = token.casefold()
                if low in {"on", "enable", "启用", "开启"}:
                    target.enabled = True
                    changed_notes.append("状态=启用")
                elif low in {"off", "disable", "pause", "暂停", "禁用"}:
                    target.enabled = False
                    changed_notes.append("状态=暂停")
                elif "=" in token:
                    k, v = token.split("=", 1)
                    k = k.strip().casefold()
                    v = v.strip()
                    if k in {"alias", "name", "别名", "昵称"}:
                        target.alias = v[:40]
                        changed_notes.append(f"别名={target.alias or '无'}")
                    elif k in {"group", "分组", "组"}:
                        target.group = (v or DEFAULT_GROUP)[:32]
                        changed_notes.append(f"分组={target.group}")
                    elif k in {"min", "price", "门槛", "最低价"}:
                        parsed = parse_price_threshold(v)
                        if parsed is None:
                            yield event.plain_result(f"无法识别的价格门槛：{v}（示例：1d、50e、20c、0）")
                            return
                        target.min_price_amount, target.min_price_currency = parsed
                        changed_notes.append(
                            f"门槛={format_threshold_zh(target.min_price_amount, target.min_price_currency)}"
                        )
                    elif k in {"live", "ws", "实时"}:
                        target.live = v.casefold() in {"1", "true", "on", "yes", "是", "开"}
                        changed_notes.append(f"实时={'开启' if target.live else '关闭'}")
            if not changed_notes:
                yield event.plain_result(
                    "未识别到有效修改参数。可用参数：alias=... group=... min=1d live=on/off on/off"
                )
                return
            target.from_preset = False
            display = target.display_name
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("保存修改失败，请稍后重试。")
            return
        self._engine.trigger_reconcile()
        yield event.plain_result(f"✅ 已更新 {display}：{'，'.join(changed_notes)}")

    @filter.command("市集删除")
    async def cmd_remove_target(self, event: AstrMessageEvent):
        """移除指定监控目标。"""
        if not self._can_manage(event):
            yield event.plain_result("当前插件已开启仅管理员可修改监控名单。")
            return
        await self._ensure_state_loaded()
        query = self._command_argument(event)
        if not query:
            yield event.plain_result("格式：/市集删除 <账号或别名>")
            return

        async with self._state_lock:
            target = self._find_target_locked(query)
            if target is None:
                yield event.plain_result(f"未找到监控目标「{query}」。")
                return
            removed_name = target.display_name
            removed_key = target.key
            self._targets.pop(removed_key, None)
            for sub in self._subscriptions.values():
                if removed_key in sub.accounts:
                    sub.accounts = [a for a in sub.accounts if a != removed_key]
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("删除保存失败，请稍后重试。")
            return
        self._engine.trigger_reconcile()
        yield event.plain_result(f"🗑 已移除监控目标：{removed_name}")

    @filter.command("市集列表")
    async def cmd_list_targets(self, event: AstrMessageEvent):
        """查看当前全部（或指定分组）监控目标。"""
        await self._ensure_state_loaded()
        group_filter = self._command_argument(event)
        async with self._state_lock:
            if self._merge_preset_targets_locked():
                await self._save_state_locked()
            targets = [copy.deepcopy(t) for t in self._targets.values()]
        yield event.plain_result(
            format_target_list(
                targets,
                active_live_keys=self._engine.active_live_keys,
                group_filter=group_filter,
            )
        )

    @filter.command("市集订阅")
    async def cmd_subscribe(self, event: AstrMessageEvent):
        """将当前 QQ 群或私聊订阅 PoE2 市集上架通知。"""
        await self._ensure_state_loaded()
        umo = self._current_umo(event)
        if not umo:
            yield event.plain_result("无法识别当前会话，订阅失败。")
            return
        arg = self._command_argument(event)
        tokens = arg.split() if arg else []

        min_override: tuple[float, str] | None = None
        scope_tokens: list[str] = []
        for token in tokens:
            if "=" in token:
                k, v = token.split("=", 1)
                if k.strip().casefold() in {"min", "price", "门槛", "最低价"}:
                    parsed = parse_price_threshold(v.strip())
                    if parsed is None:
                        yield event.plain_result(
                            f"价格门槛格式不正确：{v}（支持如 1d、0.5神圣、50e、20c、0）"
                        )
                        return
                    min_override = parsed
                    continue
            scope_tokens.append(token)

        async with self._state_lock:
            sub = copy.deepcopy(
                self._subscriptions.get(umo)
                or ChatSubscription(umo=umo, subscribe_all=False)
            )
            if not scope_tokens:
                # Default: subscribe all if brand new or empty.
                if umo not in self._subscriptions or (
                    not sub.subscribe_all and not sub.groups and not sub.accounts
                ):
                    sub.subscribe_all = True
            else:
                for token in scope_tokens:
                    low = token.casefold()
                    if low in {"all", "全部", "所有", "*"}:
                        sub.subscribe_all = True
                        sub.groups = []
                        sub.accounts = []
                    elif token.startswith(("分组:", "分组：", "group:", "组:")):
                        grp = token.split(":", 1)[-1].split("：", 1)[-1].strip()
                        if grp:
                            sub.subscribe_all = False
                            if grp not in sub.groups:
                                sub.groups.append(grp)
                    else:
                        target = self._find_target_locked(token)
                        if target is not None:
                            sub.subscribe_all = False
                            if target.key not in sub.accounts:
                                sub.accounts.append(target.key)
                        else:
                            # If matches an existing group name directly, subscribe that group.
                            existing_groups = {
                                t.group.casefold(): t.group
                                for t in self._targets.values()
                            }
                            if low in existing_groups:
                                grp_name = existing_groups[low]
                                sub.subscribe_all = False
                                if grp_name not in sub.groups:
                                    sub.groups.append(grp_name)
                            else:
                                yield event.plain_result(
                                    f"未找到账号或分组「{token}」。\n"
                                    "示例：/市集订阅 全部 min=1d 或 /市集订阅 分组:热门主播 或 /市集订阅 Fubgun"
                                )
                                return

            if min_override is not None:
                sub.min_price_amount, sub.min_price_currency = min_override

            self._subscriptions[umo] = sub
            targets_copy = {k: copy.deepcopy(t) for k, t in self._targets.items()}
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("保存订阅失败，请稍后重试。")
            return
        self._engine.trigger_reconcile()

        enabled_hint = (
            ""
            if self._get_config("monitor_enabled", False)
            else "\n⚠ 当前监控总开关未启用，请管理员在 AstrBot 插件设置中开启 monitor_enabled。"
        )
        yield event.plain_result(
            f"✅ 本会话订阅已更新：{format_subscription_summary(sub, targets_copy)}{enabled_hint}"
        )

    @filter.command("市集门槛")
    async def cmd_set_threshold(self, event: AstrMessageEvent):
        """快速设置当前 QQ 群/私聊的最低推送价格门槛。"""
        await self._ensure_state_loaded()
        umo = self._current_umo(event)
        if not umo:
            yield event.plain_result("无法识别当前会话。")
            return
        arg = self._command_argument(event)
        parsed = parse_price_threshold(arg)
        if parsed is None:
            yield event.plain_result(
                "格式：/市集门槛 <价格>\n"
                "示例：/市集门槛 1d（仅推 ≥1 神圣石）、/市集门槛 50e（仅推 ≥50 崇高石）、/市集门槛 0（推送全部）"
            )
            return

        async with self._state_lock:
            sub = self._subscriptions.get(umo)
            if sub is None:
                sub = ChatSubscription(umo=umo, subscribe_all=True)
                self._subscriptions[umo] = sub
            sub.min_price_amount, sub.min_price_currency = parsed
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("保存门槛设置失败，请稍后重试。")
            return
        yield event.plain_result(
            f"✅ 本会话最低推送价格已设为：{format_threshold_zh(parsed[0], parsed[1])}"
        )

    @filter.command("市集退订")
    async def cmd_unsubscribe(self, event: AstrMessageEvent):
        """取消当前 QQ 群/私聊的全部或部分订阅。"""
        await self._ensure_state_loaded()
        umo = self._current_umo(event)
        if not umo:
            yield event.plain_result("无法识别当前会话。")
            return
        arg = self._command_argument(event)
        tokens = arg.split() if arg else []

        async with self._state_lock:
            sub = self._subscriptions.get(umo)
            if sub is None:
                yield event.plain_result("当前会话尚未订阅市集通知。")
                return
            if not tokens or any(t.casefold() in {"all", "全部", "所有"} for t in tokens):
                self._subscriptions.pop(umo, None)
                ok = await self._save_state_locked()
                if ok:
                    yield event.plain_result("✅ 已取消当前会话的全部市集上架通知。")
                else:
                    yield event.plain_result("取消订阅保存失败，请稍后重试。")
                return

            for token in tokens:
                if token.startswith(("分组:", "分组：", "group:", "组:")):
                    grp = token.split(":", 1)[-1].split("：", 1)[-1].strip()
                    sub.groups = [g for g in sub.groups if g.casefold() != grp.casefold()]
                else:
                    target = self._find_target_locked(token)
                    key = target.key if target else normalize_account_key(token)
                    sub.accounts = [a for a in sub.accounts if a != key]
                    sub.groups = [g for g in sub.groups if g.casefold() != token.casefold()]
            if not sub.subscribe_all and not sub.groups and not sub.accounts:
                self._subscriptions.pop(umo, None)
                remaining_msg = "当前会话已无剩余订阅，已自动退订。"
            else:
                targets_copy = {k: copy.deepcopy(t) for k, t in self._targets.items()}
                remaining_msg = f"当前订阅：{format_subscription_summary(sub, targets_copy)}"
            ok = await self._save_state_locked()

        if not ok:
            yield event.plain_result("保存退订更改失败，请稍后重试。")
            return
        yield event.plain_result(f"✅ 已更新退订设置。{remaining_msg}")

    @filter.command("市集后台")
    async def cmd_webui(self, event: AstrMessageEvent):
        """查看内置 Web 管理后台的运行状态与访问地址。"""
        await self._ensure_state_loaded()
        if self._web_server.is_running:
            has_pwd = bool(str(self._get_config("webui_password", "") or "").strip())
            host = str(self._get_config("webui_host", "127.0.0.1") or "127.0.0.1")
            port = self._web_server._bound_port
            public_hint = (
                f"\n外网/局域网访问请用：http://<服务器IP>:{port}"
                if host in {"0.0.0.0", "::"}
                else "\n当前仅监听本机 127.0.0.1；如需局域网/公网访问，请在插件配置将 webui_host 改为 0.0.0.0 并设置 webui_password。"
            )
            yield event.plain_result(
                f"🖥 PoE2 市集监控 Web 管理后台：🟢 运行中\n"
                f"访问地址：{self._web_server.bound_url}\n"
                f"访问密码：{'已启用保护' if has_pwd else '未设置（公开访问）'}"
                f"{public_hint}"
            )
            return
        if self._web_server.last_start_error:
            yield event.plain_result(
                f"🖥 Web 管理后台启动异常：{self._web_server.last_start_error}"
            )
            return
        yield event.plain_result(
            "🖥 Web 管理后台当前未启用，请在 AstrBot 插件设置中开启 webui_enabled 并重载插件。"
        )

    @filter.command("市集会话")
    async def cmd_set_session(self, event: AstrMessageEvent):
        """仅限私聊：设置或刷新国服/国际服 POESESSID（免进 WebUI）。"""
        is_private = getattr(event, "is_private_chat", None)
        if callable(is_private) and not is_private():
            yield event.plain_result(
                "⚠ 为保护账号安全，/市集会话 仅限私聊机器人使用！若已发到群聊请立即撤回并重新登录市集刷新 Cookie。"
            )
            return
        if not self._can_manage(event):
            yield event.plain_result("当前插件已开启仅管理员可修改全局设置。")
            return
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        if not arg:
            yield event.plain_result(
                "格式：/市集会话 <POESESSID>（支持直接粘贴 POESESSID=xxx；传 /市集会话 清除 可清除私聊会话并回退 WebUI 配置）"
            )
            return
        if arg.strip().casefold() in {"clear", "清除", "清空", "delete"}:
            self._engine.set_runtime_session_id("")
            await self.put_kv_data(KV_RUNTIME_SESSION_KEY, "")
            self._engine.trigger_reconcile()
            yield event.plain_result("✅ 已清除通过私聊设置的 POESESSID（若 WebUI 已填写则改用 WebUI 配置）。")
            return

        cleaned = self._engine.set_runtime_session_id(arg)
        if not cleaned:
            yield event.plain_result("POESESSID 格式无效，请复制浏览器 Cookie 中 POESESSID 的值后重试。")
            return
        await self.put_kv_data(KV_RUNTIME_SESSION_KEY, cleaned)
        self._engine.trigger_reconcile()
        srv = region_label(self._engine.configured_region())
        yield event.plain_result(
            f"✅ 已保存{srv} POESESSID（不会在日志或群聊输出），已自动重新触发监控与实时监听。"
        )

    @filter.command("商查")
    async def cmd_quick_lookup(self, event: AstrMessageEvent):
        """快捷查询指定主播或任意 PoE2 账号的最新市集上架（直接出卡片图）。"""
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        parts = arg.split()
        if not parts:
            async with self._state_lock:
                names = [
                    (t.alias or t.account)
                    for t in sorted(
                        self._targets.values(),
                        key=lambda x: (x.group, x.alias or x.account),
                    )
                ]
            sample = "、".join(names[:8]) if names else "锦鲤#2050"
            yield event.plain_result(
                "格式：/商查 <别名或账号#编号> [条数，默认5]\n"
                f"示例：/商查 {sample.split('、')[0]}\n"
                + (f"已监控快捷别名：{sample}" if names else "也支持直接查询未加入监控的任意 PoE2 账号#编号。")
            )
            return

        query = parts[0]
        limit = 5
        if len(parts) >= 2:
            try:
                limit = max(1, min(10, int(parts[1])))
            except ValueError:
                limit = 5

        async with self._state_lock:
            watched = self._find_target_locked(query)
            watched_key = watched.key if watched is not None else ""

        try:
            ctx = await self._engine.refresh_league()
        except TradeApiError as exc:
            yield event.plain_result(f"识别当前赛季失败：{exc}")
            return

        if watched_key:
            query_id = await self._engine.poll_target(
                watched_key, ctx=ctx, refresh_recent=True
            )
            async with self._state_lock:
                updated = copy.deepcopy(self._targets.get(watched_key))
            if updated is None:
                yield event.plain_result("目标不存在或已被删除。")
                return
            if updated.last_error:
                yield event.plain_result(f"查询 {updated.display_name} 失败：{updated.last_error}")
                return
            if not updated.recent_listings:
                yield event.plain_result(
                    f"📦 {updated.display_name}（赛季：{ctx.league}）当前市集暂无在售物品。"
                )
                return
            shown_n = min(limit, len(updated.recent_listings))
            srv_lbl = region_label(ctx.region)
            subtitle = f"{srv_lbl} · 赛季：{ctx.league}  ·  市集商查（展示 {shown_n}/{len(updated.recent_listings)} 件）"
            png_bytes, trade_url = await self._render_target_card(
                updated,
                updated.recent_listings,
                limit=limit,
                mode_badge="市集商查",
                subtitle=subtitle,
            )
            if png_bytes:
                chain: list[Any] = [self._png_to_image_component(png_bytes)]
                if trade_url:
                    chain.append(Plain(f"\n🔗 市集直达：{trade_url}"))
                yield event.chain_result(chain)
                return
            show_mods = bool(self._get_config("show_item_mods", True))
            yield event.plain_result(
                format_recent_listings(
                    updated,
                    updated.recent_listings,
                    limit=limit,
                    show_mods=show_mods,
                    max_mods=4,
                )
            )
            return

        # Ad-hoc lookup for any arbitrary PoE2 account not yet in watch list!
        account_name = clean_account_name(query)
        session_id = self._engine._active_session_id()
        try:
            query_id, item_ids, total = await self._client.search_account_listings(
                ctx.league, account_name, session_id=session_id
            )
        except TradeApiError as exc:
            yield event.plain_result(f"查询 {account_name} 失败：{exc}")
            return

        if not item_ids:
            hint = "" if "#" in account_name else "（提示：国际服账号通常需带 #四位数字 编号）"
            yield event.plain_result(
                f"📦 {account_name}（赛季：{ctx.league}）当前市集暂无在售物品。{hint}"
            )
            return

        try:
            raw_entries = await self._client.fetch_listings(
                query_id,
                item_ids[:limit],
                session_id=session_id,
                max_items=limit,
            )
        except TradeApiError as exc:
            yield event.plain_result(f"拉取 {account_name} 物品详情失败：{exc}")
            return

        temp_target = WatchTarget(
            account=account_name,
            alias="",
            group="临时商查",
            league_name=ctx.league,
            last_query_id=query_id,
        )
        max_mods = int(self._get_config("max_mods_per_item", 4) or 4)
        listings = [
            item
            for entry in raw_entries
            if (
                item := normalize_fetched_listing(
                    entry,
                    target=temp_target,
                    league=ctx.league,
                    query_id=query_id,
                    rates=ctx.rates,
                    max_mods=max_mods,
                    region=ctx.region,
                )
            )
            is not None
        ]
        if not listings:
            yield event.plain_result(f"📦 {account_name} 未能解析到有效在售物品。")
            return

        srv_lbl = region_label(ctx.region)
        subtitle = f"{srv_lbl} · 赛季：{ctx.league}  ·  共在售 {total} 件（展示最新 {len(listings)} 件）"
        png_bytes, trade_url = await self._render_target_card(
            temp_target,
            listings,
            limit=limit,
            mode_badge="临时商查",
            subtitle=subtitle,
        )
        if png_bytes:
            chain = [self._png_to_image_component(png_bytes)]
            extra = []
            if trade_url:
                extra.append(f"🔗 市集直达：{trade_url}")
            extra.append(f"💡 发送 /市集添加 {account_name} 可加入自动监控")
            chain.append(Plain("\n" + "\n".join(extra)))
            yield event.chain_result(chain)
            return

        show_mods = bool(self._get_config("show_item_mods", True))
        yield event.plain_result(
            format_recent_listings(
                temp_target,
                listings,
                limit=limit,
                show_mods=show_mods,
                max_mods=max_mods,
            )
        )

    @filter.command("市集最近")
    async def cmd_recent(self, event: AstrMessageEvent):
        """查看指定主播/玩家的最近上架记录。"""
        await self._ensure_state_loaded()
        arg = self._command_argument(event)
        parts = arg.split()
        if not parts:
            yield event.plain_result("格式：/市集最近 <账号或别名> [展示条数]")
            return
        query = parts[0]
        limit = 5
        if len(parts) >= 2:
            try:
                limit = max(1, min(10, int(parts[1])))
            except ValueError:
                limit = 5

        async with self._state_lock:
            target = self._find_target_locked(query)
            if target is None:
                yield event.plain_result(f"未找到监控目标「{query}」，请先发送 /市集列表 查看。")
                return
            snapshot = copy.deepcopy(target)

        if snapshot.recent_listings:
            league = str(
                snapshot.recent_listings[0].get("league") or snapshot.league_name or ""
            )
            shown_n = min(limit, len(snapshot.recent_listings))
            subtitle = (
                f"赛季：{league}  ·  最近上架（展示 {shown_n}/{len(snapshot.recent_listings)} 件）"
                if league
                else f"最近上架（展示 {shown_n}/{len(snapshot.recent_listings)} 件）"
            )
            png_bytes, trade_url = await self._render_target_card(
                snapshot,
                snapshot.recent_listings,
                limit=limit,
                mode_badge="最近上架",
                subtitle=subtitle,
            )
            if png_bytes:
                chain: list[Any] = [self._png_to_image_component(png_bytes)]
                if trade_url:
                    chain.append(Plain(f"\n🔗 市集直达：{trade_url}"))
                yield event.chain_result(chain)
                return

        show_mods = bool(self._get_config("show_item_mods", True))
        max_mods = int(self._get_config("max_mods_per_item", 4) or 4)
        yield event.plain_result(
            format_recent_listings(
                snapshot,
                snapshot.recent_listings,
                limit=limit,
                show_mods=show_mods,
                max_mods=max_mods,
            )
        )

    @filter.command("市集立即检查")
    async def cmd_check_now(self, event: AstrMessageEvent):
        """手动立即检查指定监控目标的最新上架（仍受限流保护）。"""
        await self._ensure_state_loaded()
        query = self._command_argument(event)
        if not query:
            yield event.plain_result("格式：/市集立即检查 <账号或别名>")
            return

        async with self._state_lock:
            target = self._find_target_locked(query)
            if target is None:
                yield event.plain_result(f"未找到监控目标「{query}」。")
                return
            target_key = target.key
            display = target.display_name

        try:
            ctx = await self._engine.refresh_league()
            query_id = await self._engine.poll_target(
                target_key, ctx=ctx, refresh_recent=True
            )
        except TradeApiError as exc:
            yield event.plain_result(f"检查 {display} 失败：{exc}")
            return

        async with self._state_lock:
            updated = copy.deepcopy(self._targets.get(target_key))
        if updated is None:
            yield event.plain_result(f"已完成检查，但目标 {display} 已被删除。")
            return
        if updated.last_error:
            yield event.plain_result(f"检查 {display} 出现异常：{updated.last_error}")
            return

        show_mods = bool(self._get_config("show_item_mods", True))
        if not query_id and not updated.recent_listings:
            yield event.plain_result(f"✅ 已检查 {display}（赛季：{ctx.league}），当前市集暂无在售物品。")
            return
        if updated.recent_listings:
            shown_n = min(5, len(updated.recent_listings))
            subtitle = f"赛季：{ctx.league}  ·  手动刷新（展示 {shown_n}/{len(updated.recent_listings)} 件）"
            png_bytes, trade_url = await self._render_target_card(
                updated,
                updated.recent_listings,
                limit=5,
                mode_badge="实时刷新",
                subtitle=subtitle,
            )
            if png_bytes:
                chain: list[Any] = [self._png_to_image_component(png_bytes)]
                if trade_url:
                    chain.append(Plain(f"\n🔗 市集直达：{trade_url}"))
                yield event.chain_result(chain)
                return
        yield event.plain_result(
            f"✅ 已完成手动检查（赛季：{ctx.league}）\n"
            + format_recent_listings(
                updated,
                updated.recent_listings,
                limit=5,
                show_mods=show_mods,
                max_mods=4,
            )
        )

    @filter.command("市集状态")
    async def cmd_status(self, event: AstrMessageEvent):
        """查看插件运行状态、赛季汇率、限流健康度与当前群订阅。"""
        await self._ensure_state_loaded()
        try:
            ctx = await self._engine.refresh_league()
            league = ctx.league
            rates = ctx.rates
        except TradeApiError:
            league = self._engine.current_league
            rates = self._engine.current_rates

        umo = self._current_umo(event)
        async with self._state_lock:
            targets = [copy.deepcopy(t) for t in self._targets.values()]
            chat_sub = copy.deepcopy(self._subscriptions.get(umo))

        poll_interval = int(self._get_config("poll_interval_seconds", 180) or 180)
        live_max = int(self._get_config("live_search_max_accounts", 10) or 10)
        region = self._engine.configured_region()
        raw_sid = self._engine.sanitize_session_id(
            self._engine.runtime_session_id
            or str(self._get_config("poe2_session_id", "") or "")
        )
        yield event.plain_result(
            format_status_panel(
                monitor_enabled=bool(self._get_config("monitor_enabled", False)),
                region=region,
                league=league,
                rates=rates,
                targets=targets,
                active_live_keys=self._engine.active_live_keys,
                has_session=bool(raw_sid),
                session_invalid=self._engine.session_invalid,
                live_enabled=bool(self._get_config("live_search_enabled", True)),
                live_max_accounts=live_max,
                live_error=self._engine.last_live_error,
                poll_interval_seconds=max(30, min(3600, poll_interval)),
                rate_limit_search=self._rate_limiter.status_summary("search"),
                rate_limit_fetch=self._rate_limiter.status_summary("fetch"),
                chat_sub=chat_sub,
                league_error=self._client.last_league_error,
            )
        )
