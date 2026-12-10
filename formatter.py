"""Simplified Chinese message formatting for QQ notifications and commands."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .localization import (
    ExchangeRates,
    format_decimal_amount,
    format_threshold_zh,
)
from .models import ChatSubscription, WatchTarget
from .poe2_client import build_trade_search_url, normalize_region, region_label, server_http_base


def format_listing_time(iso_text: str | None) -> str:
    """Format an ISO-8601 UTC timestamp into local ``MM-DD HH:MM``."""
    raw = str(iso_text or "").strip()
    if not raw:
        return "时间未知"
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone()
        return local_dt.strftime("%m-%d %H:%M")
    except ValueError:
        return raw[:16]


def format_price_with_estimate(listing: dict[str, Any]) -> str:
    """Format listing price plus Divine equivalent estimate when priced in non-Divine."""
    price_text = str(listing.get("price_text") or "未标价")
    currency = str(listing.get("price_currency") or "").casefold()
    div_val = listing.get("divine_value")
    if (
        div_val is not None
        and currency
        and currency not in {"divine", "divineorb"}
        and float(div_val) >= 0.01
    ):
        return f"{price_text}（≈ {format_decimal_amount(round(float(div_val), 2))} 神圣石）"
    return price_text


def format_single_listing_lines(
    listing: dict[str, Any],
    *,
    show_mods: bool = True,
    max_mods: int = 4,
) -> list[str]:
    """Render one listing into readable QQ message lines."""
    emoji = str(listing.get("rarity_emoji") or "📦")
    rarity_zh = str(listing.get("rarity_zh") or "物品")
    item_name = str(listing.get("item_name") or "未知物品")

    meta_parts: list[str] = []
    if listing.get("ilvl"):
        meta_parts.append(f"物等 {listing['ilvl']}")
    if listing.get("corrupted"):
        meta_parts.append("已腐化")
    meta_suffix = f"（{'｜'.join(meta_parts)}）" if meta_parts else ""

    lines = [f"{emoji} [{rarity_zh}] {item_name}{meta_suffix}"]

    sniper_hits = listing.get("sniper_hits") or []
    if sniper_hits:
        lines.append(f"   🎯 狙击命中：{' / '.join(str(x) for x in sniper_hits[:5])}")
    if listing.get("sale_status") == "sold":
        dur = str(listing.get("duration_text") or "").strip()
        conf = "高置信直购" if listing.get("sale_confidence") == "high" else "疑似已售"
        dur_part = f" · 在架 {dur}" if dur else ""
        lines.append(f"   💰 {conf}{dur_part}")

    price_str = format_price_with_estimate(listing)
    if listing.get("price_dropped") and listing.get("old_price_text"):
        pct = listing.get("price_drop_pct")
        pct_str = f"-{pct:g}%" if isinstance(pct, (int, float)) else "降价"
        price_str = f"📉 {price_str}（原 {listing['old_price_text']}，{pct_str}）"
    method = str(listing.get("method") or "市集上架")
    when = format_listing_time(listing.get("indexed"))
    lines.append(f"   💰 {price_str}｜{method}｜{when}")

    if show_mods and max_mods > 0:
        mods = listing.get("mods") or []
        for mod in mods[:max_mods]:
            lines.append(f"   • {mod}")

    return lines


def format_listing_notification(
    target: WatchTarget,
    listings: list[dict[str, Any]],
    *,
    source_mode: str = "poll",
    max_details: int = 4,
    show_mods: bool = True,
    max_mods: int = 4,
) -> str:
    """Format a batched QQ push notification for one player's newly listed items."""
    if not listings:
        return ""
    if source_mode == "price_drop":
        badge = "📉降价捡漏"
        action_text = f"降价 {len(listings)} 件物品"
    elif source_mode == "fast_sell":
        badge = "🔥爆款秒卖"
        action_text = f"疑似快速售出 {len(listings)} 件热门装备"
    else:
        badge = "⚡实时" if source_mode == "live" else "🔄轮询"
        action_text = f"新上架 {len(listings)} 件物品"
    group_tag = f"[{target.group}] " if target.group else ""
    has_sniper = any(item.get("sniper_hits") for item in listings)
    sniper_prefix = "🎯【狙击命中】" if has_sniper else "🛒 "
    header = f"{sniper_prefix}{group_tag}{target.display_name} {action_text}（{badge}）"
    lines = [header]

    visible = listings[: max(1, max_details)]
    for item in visible:
        lines.extend(
            format_single_listing_lines(
                item, show_mods=show_mods, max_mods=max_mods
            )
        )

    hidden = len(listings) - len(visible)
    if hidden > 0:
        lookup_hint = target.alias or target.account
        lines.append(
            f"……另有 {hidden} 件新上架已折叠，发送 /市集最近 {lookup_hint} 查看更多。"
        )

    league = str(listings[0].get("league") or target.league_name or "")
    if ":" in league and league.split(":", 1)[0] in {"cn", "international"}:
        league = league.split(":", 1)[1]
    query_id = str(listings[0].get("query_id") or target.last_query_id or "")
    region = str(listings[0].get("region") or "international")
    trade_url = build_trade_search_url(league, query_id, region=region)
    if trade_url:
        lines.append(f"🔗 市集直达：{trade_url}")

    return "\n".join(lines)


def format_recent_listings(
    target: WatchTarget,
    listings: list[dict[str, Any]],
    *,
    limit: int = 6,
    show_mods: bool = True,
    max_mods: int = 3,
) -> str:
    """Format cached or freshly fetched recent listings for ``/市集最近``."""
    if not listings:
        return (
            f"📋 {target.display_name} 暂无已记录的上架物品。\n"
            f"提示：首次检查会建立基线，你也可以发送 /市集立即检查 {target.alias or target.account} 拉取最新列表。"
        )
    shown = listings[: max(1, limit)]
    lines = [
        f"📋 [{target.group}] {target.display_name} 最近上架（展示 {len(shown)}/{len(listings)} 件）："
    ]
    for item in shown:
        lines.extend(
            format_single_listing_lines(
                item, show_mods=show_mods, max_mods=max_mods
            )
        )
    league = str(shown[0].get("league") or target.league_name or "")
    if ":" in league and league.split(":", 1)[0] in {"cn", "international"}:
        league = league.split(":", 1)[1]
    query_id = str(shown[0].get("query_id") or target.last_query_id or "")
    region = str(shown[0].get("region") or "international")
    trade_url = build_trade_search_url(league, query_id, region=region)
    if trade_url:
        lines.append(f"🔗 市集直达：{trade_url}")
    return "\n".join(lines)


def format_target_list(
    targets: list[WatchTarget],
    *,
    active_live_keys: set[str],
    group_filter: str = "",
    owner_mode: str = "",
) -> str:
    """Format monitored players grouped by category (with owner separation)."""
    filtered = targets
    if group_filter:
        gf = group_filter.casefold()
        filtered = [t for t in targets if t.group.casefold() == gf]

    if not filtered:
        if owner_mode == "mine":
            return "你当前还没有添加或单独订阅任何监控目标。"
        if owner_mode == "others":
            return "当前没有其他群友添加的监控目标。"
        if group_filter:
            return f"分组「{group_filter}」下暂无监控目标。"
        return (
            "当前还没有任何监控目标。\n"
            "发送 /市集添加 <账号#编号> [别名] [分组] [最低价] [live] 开始添加，"
            "或使用 /市集批量添加 一次性导入多人。"
        )

    title_suffix = (
        "（仅我的）"
        if owner_mode == "mine"
        else ("（仅其他群友）" if owner_mode == "others" else "")
    )
    lines = [f"👀 PoE2 市集监控名单{title_suffix}（共 {len(filtered)} 人）："]

    def _render_section(section_title: str, section_items: list[WatchTarget]) -> None:
        if section_title:
            lines.append(f"\n══ {section_title}（{len(section_items)}人） ══")
        grouped: dict[str, list[WatchTarget]] = {}
        for target in section_items:
            grouped.setdefault(target.group, []).append(target)
        for group_name in sorted(grouped.keys()):
            lines.append(f"【{group_name}】（{len(grouped[group_name])}人）")
            for t in sorted(grouped[group_name], key=lambda x: (x.alias or x.account).casefold()):
                if not t.enabled:
                    mode_tag = "⏸暂停"
                elif t.key in active_live_keys:
                    mode_tag = "⚡实时在线"
                elif t.live:
                    mode_tag = "⚡实时(轮询兜底)"
                else:
                    mode_tag = "🔄轮询"
                price_tag = (
                    f"｜门槛 {format_threshold_zh(t.min_price_amount, t.min_price_currency)}"
                    if t.min_price_amount > 0
                    else ""
                )
                owner_tag = (
                    f"｜👤{t.owner_name}"
                    if (not t.owner_is_admin and t.owner_name)
                    else ""
                )
                err_tag = f"｜⚠ {t.last_error[:30]}" if t.last_error else ""
                lines.append(
                    f"- {t.display_name} [{mode_tag}]{owner_tag}{price_tag}｜已推送 {t.total_notified} 件{err_tag}"
                )

    admin_items = [t for t in filtered if t.owner_is_admin]
    other_items = [t for t in filtered if not t.owner_is_admin]
    if not owner_mode and admin_items and other_items:
        _render_section("⭐ 我的 / 管理员名单", admin_items)
        _render_section("👥 其他群友名单", other_items)
    else:
        _render_section("", filtered)
    return "\n".join(lines)


def format_subscription_summary(
    sub: ChatSubscription | None, targets_by_key: dict[str, WatchTarget]
) -> str:
    """Format one chat's subscription status."""
    if sub is None:
        return "未订阅（发送 /市集订阅 开启本群/私聊通知）"
    if sub.subscribe_all:
        scope = "全部监控目标"
    else:
        parts: list[str] = []
        if sub.groups:
            parts.append("分组：" + "、".join(sub.groups))
        if sub.accounts:
            names = [
                targets_by_key[k].display_name if k in targets_by_key else k
                for k in sub.accounts
            ]
            parts.append("指定账号：" + "、".join(names[:8]) + (" 等" if len(names) > 8 else ""))
        scope = "；".join(parts) if parts else "未选择具体目标"
    threshold = format_threshold_zh(sub.min_price_amount, sub.min_price_currency)
    return f"已订阅（范围：{scope}｜价格门槛：{threshold}）"


def format_status_panel(
    *,
    monitor_enabled: bool,
    region: str = "international",
    league: str,
    rates: ExchangeRates,
    targets: list[WatchTarget],
    active_live_keys: set[str],
    has_session: bool,
    session_invalid: bool,
    valid_session_count: int = 0,
    user_session_count: int = 0,
    require_user_session: bool = True,
    live_enabled: bool = False,
    live_max_accounts: int = 10,
    live_error: str | None = None,
    poll_interval_seconds: int,
    rate_limit_search: str,
    rate_limit_fetch: str,
    chat_sub: ChatSubscription | None,
    league_error: str | None = None,
) -> str:
    """Render a comprehensive system & subscription status panel with push diagnostics."""
    norm_region = normalize_region(region)
    is_cn = norm_region == "cn"
    enabled_targets = [t for t in targets if t.enabled]
    live_capacity = min(len(enabled_targets), max(1, live_max_accounts))

    if valid_session_count > 0:
        live_part = (
            f"，WebSocket 在线 {len(active_live_keys)}/{live_capacity}"
            if live_enabled
            else "，后台使用 POESESSID 持续轮询"
        )
        session_text = (
            f"🟢 有效会话 {valid_session_count} 个（群友绑定 {user_session_count} 个{live_part}）"
        )
    elif session_invalid:
        session_text = "🔴 会话池已全部失效（请私聊机器人发送 /市集会话 <POESESSID> 更新）"
    elif has_session:
        session_text = "🟡 已配置会话（等待验证）"
    else:
        session_text = "🔴 未绑定 POESESSID（私聊机器人发送 /市集会话 <POESESSID> 或 /市集教程）"

    rate_parts: list[str] = []
    if rates.divine_in_exalted > 0:
        rate_parts.append(f"1 神圣 ≈ {format_decimal_amount(round(rates.divine_in_exalted, 1))} 崇高")
    if rates.divine_in_chaos > 0:
        rate_parts.append(f"1 神圣 ≈ {format_decimal_amount(round(rates.divine_in_chaos, 1))} 混沌")
    rate_text = (
        "｜".join(rate_parts)
        if rate_parts
        else ("未设置（可在插件设置填写 cn_divine_exalted_rate）" if is_cn else "暂未获取")
    )

    diag_warnings: list[str] = []
    if not monitor_enabled:
        diag_warnings.append("插件总开关 monitor_enabled 未开启")
    if (is_cn or require_user_session) and valid_session_count == 0:
        diag_warnings.append("尚无有效 POESESSID（请私聊机器人发送 /市集会话 <POESESSID> 或 /市集教程）")
    if not enabled_targets:
        diag_warnings.append("尚未添加任何监控目标（发送 /市集添加）")
    if chat_sub is None:
        diag_warnings.append("当前群/私聊尚未订阅（先私聊绑定 POESESSID，再发送 /市集订阅）")
    if not league:
        diag_warnings.append("未能识别当前赛季（请检查网络配置）")

    if diag_warnings:
        diag_text = "⚠ " + "；".join(diag_warnings)
    elif active_live_keys:
        diag_text = f"🟢 实时监听正常（{len(active_live_keys)} 人 WebSocket 在线，有效会话 {valid_session_count} 个）"
    else:
        diag_text = f"🟢 POESESSID 持续轮询中（有效会话 {valid_session_count} 个，周期约 {poll_interval_seconds} 秒）"

    targets_by_key = {t.key: t for t in targets}
    lines = [
        "📊 PoE2 主播市集监控状态",
        f"推送诊断：{diag_text}",
        f"当前区服：{region_label(norm_region)}（{server_http_base(norm_region)}）",
        f"监控总开关：{'🟢 运行中' if monitor_enabled else '🔴 未启用（请在 AstrBot 插件设置中开启 monitor_enabled）'}",
        f"当前赛季：{league or '识别失败'}",
        f"参考汇率：{rate_text}",
        f"监控名单：启用 {len(enabled_targets)} / 共 {len(targets)} 人",
        f"POESESSID 会话池：{session_text}",
        f"订阅要求绑定 POESESSID：{'开启（未绑定自动发教程）' if require_user_session else '关闭'}",
        f"轮询目标周期：{poll_interval_seconds} 秒（自动遵循限流头错峰执行）",
        f"搜索限流状态：{rate_limit_search}",
        f"详情限流状态：{rate_limit_fetch}",
        f"当前对话订阅：{format_subscription_summary(chat_sub, targets_by_key)}",
    ]
    if live_error:
        lines.append(f"会话/连接提示：{live_error}")
    if league_error:
        lines.append(f"赛季识别告警：{league_error}")
    return "\n".join(lines)
