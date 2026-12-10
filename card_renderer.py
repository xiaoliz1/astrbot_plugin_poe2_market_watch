"""PoE2 dark-RPG styled PNG card renderer for QQ market listing notifications."""

from __future__ import annotations

import asyncio
import io
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .formatter import format_listing_time, format_price_with_estimate

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.card_renderer")

try:
    from PIL import Image as PilImage
    from PIL import ImageDraw, ImageFont

    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - optional runtime dependency fallback
    PilImage = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    PIL_AVAILABLE = False

CARD_WIDTH = 900
OUTER_PAD = 24
CARD_GAP = 16
ICON_BOX_SIZE = 104

# Color palette (PoE2 dark obsidian + gold RPG aesthetic)
BG_CANVAS = (12, 14, 20)
BG_HEADER = (20, 24, 36)
BG_ITEM = (21, 25, 35)
BG_ICON_BOX = (11, 13, 18)
BG_PRICE_PILL = (38, 31, 18)
BORDER_GOLD = (200, 155, 60)
BORDER_SUBTLE = (42, 50, 68)
DIVIDER_COLOR = (36, 43, 58)

TEXT_PRIMARY = (243, 234, 216)
TEXT_MUTED = (144, 155, 176)
TEXT_GOLD = (255, 210, 102)
TEXT_MOD_DEFAULT = (192, 210, 245)
TEXT_CORRUPTED = (255, 107, 107)
BG_CORRUPTED = (64, 20, 24)

# Rarity -> (border_rgb, header_tint_rgb, title_rgb, pill_bg_rgb)
RARITY_STYLES: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
    "传奇": ((196, 114, 44), (42, 26, 16), (240, 154, 78), (64, 36, 18)),
    "稀有": ((212, 178, 76), (38, 33, 18), (245, 216, 120), (58, 49, 22)),
    "魔法": ((94, 134, 232), (20, 29, 52), (144, 180, 255), (30, 45, 82)),
    "普通": ((140, 148, 164), (28, 32, 41), (226, 230, 238), (44, 50, 62)),
    "通货": ((182, 160, 114), (36, 31, 22), (228, 204, 152), (56, 48, 32)),
    "宝石": ((38, 166, 154), (17, 37, 37), (86, 214, 202), (22, 58, 56)),
    "命运卡": ((142, 186, 212), (20, 32, 42), (174, 216, 242), (30, 50, 66)),
}

# Mod prefix badge styling -> (pill_bg, pill_text, line_text)
MOD_TAG_STYLES: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
    "基底": ((34, 48, 82), (148, 182, 255), (168, 198, 255)),
    "符文": ((20, 54, 62), (92, 225, 230), (132, 232, 236)),
    "附魔": ((45, 31, 68), (198, 156, 255), (206, 174, 255)),
    "破裂": ((58, 46, 26), (228, 196, 124), (232, 204, 142)),
    "亵渎": ((24, 54, 38), (112, 228, 154), (144, 232, 176)),
    "工艺": ((38, 48, 66), (172, 194, 228), (186, 204, 232)),
}

_TAG_PREFIX_RE = re.compile(r"^\[([^\]]+)\]\s*")
_TIER_RE = re.compile(r"^[PS]\d+(?:/[PS]\d+)?$", re.IGNORECASE)

# Candidate system CJK fonts across Windows / Linux / macOS.
SYSTEM_CJK_FONTS: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/Deng.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    # Linux (Debian / Ubuntu / Alpine / Arch / CentOS)
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKSC-Regular.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/adobe-source-han-sans/SourceHanSansCN-Regular.otf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

SYSTEM_CJK_BOLD_FONTS: tuple[str, ...] = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/Dengb.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKSC-Bold.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/adobe-source-han-sans/SourceHanSansCN-Bold.otf",
    "/System/Library/Fonts/PingFang.ttc",
)

# Lightweight open-source CJK fallback font URLs for minimal Linux Docker images.
FALLBACK_FONT_URLS: tuple[str, ...] = (
    "https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
    "https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
)

_FONT_CACHE_DIR = Path(__file__).with_name("fonts")
_CACHED_REGULAR_FONT: str | None = None
_CACHED_BOLD_FONT: str | None = None


def _discover_cjk_font(custom_path: str = "", bold: bool = False) -> str | None:
    """Locate an installed Simplified Chinese TrueType/OpenType font."""
    global _CACHED_REGULAR_FONT, _CACHED_BOLD_FONT

    if custom_path:
        p = Path(custom_path)
        if p.is_file():
            return str(p)

    cached = _CACHED_BOLD_FONT if bold else _CACHED_REGULAR_FONT
    if cached and Path(cached).is_file():
        return cached

    # 1. Check plugin local fonts/ directory first.
    if _FONT_CACHE_DIR.is_dir():
        for pattern in ("*.ttf", "*.otf", "*.ttc"):
            for candidate in sorted(_FONT_CACHE_DIR.glob(pattern)):
                if candidate.stat().st_size > 100_000:
                    if bold:
                        _CACHED_BOLD_FONT = str(candidate)
                    else:
                        _CACHED_REGULAR_FONT = str(candidate)
                    return str(candidate)

    # 2. Check known system paths.
    candidates = SYSTEM_CJK_BOLD_FONTS if bold else SYSTEM_CJK_FONTS
    for path_str in candidates:
        if Path(path_str).is_file():
            if bold:
                _CACHED_BOLD_FONT = path_str
            else:
                _CACHED_REGULAR_FONT = path_str
            return path_str

    # 3. Scan Linux /usr/share/fonts recursively for CJK fonts.
    cjk_hints = ("noto", "cjk", "wqy", "han", "pingfang", "hei", "song", "yahei", "sarasa", "lxgw")
    for root_dir in (Path("/usr/share/fonts"), Path("/usr/local/share/fonts")):
        if not root_dir.is_dir():
            continue
        for ext in ("*.ttc", "*.otf", "*.ttf"):
            for fp in root_dir.rglob(ext):
                if any(h in fp.name.casefold() for h in cjk_hints):
                    found = str(fp)
                    if bold:
                        _CACHED_BOLD_FONT = found
                    else:
                        _CACHED_REGULAR_FONT = found
                    return found

    if bold:
        return _discover_cjk_font(custom_path=custom_path, bold=False)
    return None


async def ensure_cjk_font_available(
    custom_path: str = "", proxy_url: str = ""
) -> str | None:
    """Find a local CJK font, or auto-download NotoSansSC once in slim Docker."""
    found = _discover_cjk_font(custom_path=custom_path, bold=False)
    if found:
        return found

    try:
        import aiohttp
    except ImportError:
        return None

    _FONT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = _FONT_CACHE_DIR / "NotoSansSC-Regular.otf"
    if target.is_file() and target.stat().st_size > 100_000:
        return str(target)

    timeout = aiohttp.ClientTimeout(total=30)
    proxy_kwargs = {"proxy": proxy_url} if proxy_url else {}
    for url in FALLBACK_FONT_URLS:
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, **proxy_kwargs) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.read()
                    if len(data) < 500_000:
                        continue
                    target.write_bytes(data)
                    LOGGER.info("已自动下载简体中文字体用于卡片渲染：%s", target)
                    return str(target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.debug("下载回退中文字体失败（%s）：%s", url, str(exc)[:120])
    return None


def _load_font(path: str, size: int) -> Any:
    return ImageFont.truetype(path, size=size)


def _text_width(draw: Any, text: str, font: Any) -> int:
    if not text:
        return 0
    box = draw.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0])


def _text_height(draw: Any, text: str, font: Any) -> int:
    box = draw.textbbox((0, 0), text or "测", font=font)
    return int(box[3] - box[1])


def _wrap_text(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    """Wrap mixed Chinese/English text cleanly within ``max_width`` pixels."""
    if not text:
        return []
    if _text_width(draw, text, font) <= max_width:
        return [text]

    lines: list[str] = []
    current = ""
    for ch in text:
        candidate = current + ch
        if current and _text_width(draw, candidate, font) > max_width:
            lines.append(current.rstrip())
            current = ch.lstrip()
        else:
            current = candidate
    if current:
        lines.append(current.rstrip())
    return lines or [text]


def _parse_mod_line(mod_text: str) -> tuple[str, str, str]:
    """Split ``'[基底] [P1] 生命上限 +196'`` into ``(category_tag, tier_tag, body)``."""
    rest = str(mod_text or "").strip()
    cat_tag = ""
    tier_tag = ""

    for _ in range(2):
        match = _TAG_PREFIX_RE.match(rest)
        if not match:
            break
        token = match.group(1).strip()
        if not tier_tag and _TIER_RE.match(token):
            tier_tag = token.upper()
            rest = rest[match.end() :].strip()
        elif not cat_tag and token in MOD_TAG_STYLES:
            cat_tag = token
            rest = rest[match.end() :].strip()
        else:
            break
    return cat_tag, tier_tag, rest


def _draw_pill(
    draw: Any,
    x: int,
    y: int,
    text: str,
    font: Any,
    *,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    border: tuple[int, int, int] | None = None,
    pad_x: int = 9,
    pad_y: int = 3,
    radius: int = 6,
) -> tuple[int, int]:
    """Draw a rounded badge pill and return ``(width, height)``."""
    tw = _text_width(draw, text, font)
    th = _text_height(draw, text, font)
    w = tw + pad_x * 2
    h = th + pad_y * 2 + 2
    draw.rounded_rectangle(
        [x, y, x + w, y + h],
        radius=radius,
        fill=bg,
        outline=border,
        width=1 if border else 0,
    )
    box = draw.textbbox((0, 0), text, font=font)
    text_y = y + (h - (box[3] - box[1])) // 2 - box[1]
    draw.text((x + pad_x, text_y), text, font=font, fill=fg)
    return w, h


def _draw_text_vcenter(
    draw: Any, x: int, top: int, height: int, text: str, font: Any, fill: tuple[int, int, int]
) -> None:
    box = draw.textbbox((0, 0), text, font=font)
    text_y = top + (height - (box[3] - box[1])) // 2 - box[1]
    draw.text((x, text_y), text, font=font, fill=fill)


def render_market_card_png(
    *,
    title: str,
    subtitle: str,
    group_name: str,
    mode_badge: str,
    listings: list[dict[str, Any]],
    icons_by_url: dict[str, bytes] | None = None,
    show_mods: bool = True,
    max_mods: int = 4,
    hidden_count: int = 0,
    font_path: str = "",
    server_label: str = "国际服",
) -> bytes | None:
    """Render a PoE2 dark RPG item showcase card into PNG bytes.

    Returns ``None`` if Pillow or a Simplified Chinese font is unavailable,
    allowing the caller to fall back cleanly to Simplified Chinese text.
    """
    if not PIL_AVAILABLE or not listings:
        return None

    reg_font_path = _discover_cjk_font(custom_path=font_path, bold=False)
    bold_font_path = _discover_cjk_font(custom_path=font_path, bold=True) or reg_font_path
    if not reg_font_path:
        LOGGER.warning("未找到可用的简体中文字体，跳过图片渲染并回退纯文字。")
        return None

    icons_map = icons_by_url or {}

    font_title = _load_font(bold_font_path, 25)
    font_subtitle = _load_font(reg_font_path, 15)
    font_badge = _load_font(bold_font_path, 14)
    font_item_name = _load_font(bold_font_path, 21)
    font_price = _load_font(bold_font_path, 19)
    font_price_sub = _load_font(reg_font_path, 13)
    font_meta = _load_font(reg_font_path, 14)
    font_mod = _load_font(reg_font_path, 16)
    font_mod_tag = _load_font(bold_font_path, 13)
    font_footer = _load_font(reg_font_path, 13)

    # Scratch draw context for accurate height measurement before creating final canvas.
    scratch = PilImage.new("RGB", (CARD_WIDTH, 100), BG_CANVAS)
    sdraw = ImageDraw.Draw(scratch)

    header_h = 92
    inner_card_w = CARD_WIDTH - OUTER_PAD * 2
    right_col_x_rel = 18 + ICON_BOX_SIZE + 18
    right_col_w = inner_card_w - right_col_x_rel - 20

    # Pre-measure each item card's wrapped mods and total height.
    item_layouts: list[dict[str, Any]] = []
    for item in listings:
        mods_raw = (item.get("mods") or [])[: max(0, max_mods)] if show_mods else []
        parsed_mods: list[tuple[str, str, list[str]]] = []
        mods_h = 0
        for raw_mod in mods_raw:
            cat_tag, tier_tag, body = _parse_mod_line(str(raw_mod))
            prefix_w = 18  # bullet space
            if cat_tag:
                prefix_w += _text_width(sdraw, cat_tag, font_mod_tag) + 22
            if tier_tag:
                prefix_w += _text_width(sdraw, tier_tag, font_mod_tag) + 20
            avail_w = max(180, right_col_w - prefix_w)
            wrapped = _wrap_text(sdraw, body, font_mod, avail_w)
            parsed_mods.append((cat_tag, tier_tag, wrapped))
            mods_h += max(26, len(wrapped) * 24 + 4)

        price_full = format_price_with_estimate(item)
        price_main = str(item.get("price_text") or "未标价")
        price_sub = ""
        if "（" in price_full and price_full.endswith("）"):
            idx = price_full.find("（")
            price_main = price_full[:idx].strip()
            price_sub = price_full[idx + 1 : -1].strip()

        top_section_h = 74 if not price_sub else 82
        mods_block_h = (14 + mods_h + 6) if parsed_mods else 0
        content_h = top_section_h + mods_block_h
        card_h = max(ICON_BOX_SIZE + 32, content_h + 26)
        item_layouts.append(
            {
                "item": item,
                "card_h": card_h,
                "price_main": price_main,
                "price_sub": price_sub,
                "parsed_mods": parsed_mods,
            }
        )

    hidden_banner_h = 42 if hidden_count > 0 else 0
    footer_h = 38
    total_h = (
        OUTER_PAD
        + header_h
        + CARD_GAP
        + sum(layout["card_h"] for layout in item_layouts)
        + CARD_GAP * max(0, len(item_layouts) - 1)
        + (CARD_GAP + hidden_banner_h if hidden_banner_h else 0)
        + 12
        + footer_h
        + OUTER_PAD // 2
    )

    canvas = PilImage.new("RGBA", (CARD_WIDTH, total_h), (*BG_CANVAS, 255))
    draw = ImageDraw.Draw(canvas)

    # 1. Header Banner
    hx0, hy0 = OUTER_PAD, OUTER_PAD
    hx1, hy1 = CARD_WIDTH - OUTER_PAD, OUTER_PAD + header_h
    draw.rounded_rectangle(
        [hx0, hy0, hx1, hy1],
        radius=14,
        fill=BG_HEADER,
        outline=BORDER_SUBTLE,
        width=1,
    )
    # Gold accent bar on left of header
    draw.rounded_rectangle(
        [hx0, hy0 + 12, hx0 + 5, hy1 - 12],
        radius=2,
        fill=BORDER_GOLD,
    )

    cursor_x = hx0 + 20
    if group_name:
        pw, _ = _draw_pill(
            draw,
            cursor_x,
            hy0 + 18,
            group_name,
            font_badge,
            bg=(54, 44, 24),
            fg=TEXT_GOLD,
            border=(138, 108, 46),
            pad_x=10,
            pad_y=4,
        )
        cursor_x += pw + 12

    # Mode badge on top-right of header
    if mode_badge:
        mw = _text_width(draw, mode_badge, font_badge) + 22
        is_live = "实时" in mode_badge
        _draw_pill(
            draw,
            hx1 - mw - 18,
            hy0 + 18,
            mode_badge,
            font_badge,
            bg=(20, 56, 42) if is_live else (28, 42, 68),
            fg=(104, 232, 168) if is_live else (148, 186, 255),
            border=(44, 130, 92) if is_live else (68, 96, 152),
            pad_x=11,
            pad_y=4,
        )
        title_max_w = (hx1 - mw - 30) - cursor_x
    else:
        title_max_w = (hx1 - 20) - cursor_x

    # Truncate title cleanly if extremely long
    display_title = title
    while len(display_title) > 6 and _text_width(draw, display_title, font_title) > title_max_w:
        display_title = display_title[:-2] + "…"
    _draw_text_vcenter(draw, cursor_x, hy0 + 14, 34, display_title, font_title, TEXT_PRIMARY)

    # Subtitle (season, count)
    draw.text((hx0 + 20, hy0 + 58), subtitle, font=font_subtitle, fill=TEXT_MUTED)

    # 2. Item Cards
    curr_y = hy1 + CARD_GAP
    for layout in item_layouts:
        item = layout["item"]
        card_h = layout["card_h"]
        rarity_zh = str(item.get("rarity_zh") or "物品")
        border_col, tint_col, title_col, pill_bg = RARITY_STYLES.get(
            rarity_zh,
            ((96, 108, 132), (26, 30, 42), TEXT_PRIMARY, (46, 52, 68)),
        )

        cx0, cy0 = OUTER_PAD, curr_y
        cx1, cy1 = CARD_WIDTH - OUTER_PAD, curr_y + card_h

        draw.rounded_rectangle(
            [cx0, cy0, cx1, cy1],
            radius=14,
            fill=BG_ITEM,
            outline=border_col,
            width=1,
        )
        # Subtle tinted header strip inside item card
        draw.rounded_rectangle(
            [cx0 + 1, cy0 + 1, cx1 - 1, cy0 + 54],
            radius=13,
            fill=tint_col,
        )
        draw.rectangle([cx0 + 1, cy0 + 40, cx1 - 1, cy0 + 54], fill=tint_col)
        # Left rarity stripe
        draw.rounded_rectangle(
            [cx0 + 1, cy0 + 10, cx0 + 6, cy1 - 10],
            radius=2,
            fill=border_col,
        )

        # Icon box on the left
        ix0 = cx0 + 18
        iy0 = cy0 + 16
        ix1 = ix0 + ICON_BOX_SIZE
        iy1 = iy0 + ICON_BOX_SIZE
        draw.rounded_rectangle(
            [ix0, iy0, ix1, iy1],
            radius=10,
            fill=BG_ICON_BOX,
            outline=border_col,
            width=1,
        )

        icon_url = str(item.get("icon") or "").strip()
        icon_raw = icons_map.get(icon_url)
        pasted_icon = False
        if icon_raw:
            try:
                icon_img = PilImage.open(io.BytesIO(icon_raw)).convert("RGBA")
                max_inner = ICON_BOX_SIZE - 14
                icon_img.thumbnail((max_inner, max_inner), PilImage.Resampling.LANCZOS)
                paste_x = ix0 + (ICON_BOX_SIZE - icon_img.width) // 2
                paste_y = iy0 + (ICON_BOX_SIZE - icon_img.height) // 2
                canvas.alpha_composite(icon_img, (paste_x, paste_y))
                pasted_icon = True
            except Exception:
                pasted_icon = False
        if not pasted_icon:
            # Clean fallback monogram inside icon box
            mono = rarity_zh[:2]
            mw = _text_width(draw, mono, font_item_name)
            _draw_text_vcenter(
                draw,
                ix0 + (ICON_BOX_SIZE - mw) // 2,
                iy0,
                ICON_BOX_SIZE,
                mono,
                font_item_name,
                title_col,
            )

        # Right column top row: price pill anchored right
        rx0 = cx0 + right_col_x_rel
        price_main = layout["price_main"]
        price_sub = layout["price_sub"]
        p_main_w = _text_width(draw, price_main, font_price)
        p_sub_w = _text_width(draw, price_sub, font_price_sub) if price_sub else 0
        price_box_w = max(p_main_w, p_sub_w) + 28
        price_box_h = 38 if not price_sub else 54
        px0 = cx1 - 18 - price_box_w
        py0 = cy0 + 11
        draw.rounded_rectangle(
            [px0, py0, px0 + price_box_w, py0 + price_box_h],
            radius=9,
            fill=BG_PRICE_PILL,
            outline=BORDER_GOLD,
            width=1,
        )
        _draw_text_vcenter(
            draw,
            px0 + (price_box_w - p_main_w) // 2,
            py0 + 2,
            30,
            price_main,
            font_price,
            TEXT_GOLD,
        )
        if price_sub:
            _draw_text_vcenter(
                draw,
                px0 + (price_box_w - p_sub_w) // 2,
                py0 + 30,
                20,
                price_sub,
                font_price_sub,
                (212, 190, 138),
            )

        # Rarity pill + Item Name
        tx = rx0
        rw, _ = _draw_pill(
            draw,
            tx,
            cy0 + 16,
            rarity_zh,
            font_badge,
            bg=pill_bg,
            fg=title_col,
            border=border_col,
            pad_x=9,
            pad_y=3,
        )
        tx += rw + 10

        item_name = str(item.get("item_name") or "未知物品")
        name_max_w = max(120, px0 - tx - 14)
        while len(item_name) > 4 and _text_width(draw, item_name, font_item_name) > name_max_w:
            item_name = item_name[:-2] + "…"
        _draw_text_vcenter(draw, tx, cy0 + 13, 30, item_name, font_item_name, title_col)

        # Row 2: ilvl + corrupted + method + time
        meta_y = cy0 + 58
        mx = rx0
        if item.get("ilvl"):
            iw, _ = _draw_pill(
                draw,
                mx,
                meta_y,
                f"物等 {item['ilvl']}",
                font_mod_tag,
                bg=(34, 40, 56),
                fg=(188, 198, 218),
                pad_x=8,
                pad_y=2,
                radius=5,
            )
            mx += iw + 8
        if item.get("corrupted"):
            cw, _ = _draw_pill(
                draw,
                mx,
                meta_y,
                "已腐化",
                font_mod_tag,
                bg=BG_CORRUPTED,
                fg=TEXT_CORRUPTED,
                border=(168, 44, 52),
                pad_x=8,
                pad_y=2,
                radius=5,
            )
            mx += cw + 10
        if item.get("price_dropped"):
            pct = item.get("price_drop_pct")
            old_txt = str(item.get("old_price_text") or "").strip()
            drop_lbl = (
                f"降价 -{pct:g}% · 原{old_txt}"
                if isinstance(pct, (int, float)) and old_txt
                else "降价捡漏"
            )
            max_drop_w = max(90, px0 - mx - 14)
            while len(drop_lbl) > 6 and _text_width(draw, drop_lbl, font_mod_tag) + 18 > max_drop_w:
                drop_lbl = drop_lbl[:-2] + "…"
            dw, _ = _draw_pill(
                draw,
                mx,
                meta_y,
                drop_lbl,
                font_mod_tag,
                bg=(20, 62, 46),
                fg=(94, 240, 178),
                border=(52, 168, 120),
                pad_x=8,
                pad_y=2,
                radius=5,
            )
            mx += dw + 8
        sniper_hits = item.get("sniper_hits") or []
        if sniper_hits:
            sniper_lbl = "狙击: " + "/".join(str(x) for x in sniper_hits[:2])
            if len(sniper_hits) > 2:
                sniper_lbl += f"+{len(sniper_hits) - 2}"
            max_sw = max(84, px0 - mx - 14)
            while len(sniper_lbl) > 5 and _text_width(draw, sniper_lbl, font_mod_tag) + 18 > max_sw:
                sniper_lbl = sniper_lbl[:-2] + "…"
            sw, _ = _draw_pill(
                draw,
                mx,
                meta_y,
                sniper_lbl,
                font_mod_tag,
                bg=(74, 26, 32),
                fg=(255, 206, 102),
                border=(214, 92, 74),
                pad_x=8,
                pad_y=2,
                radius=5,
            )
            mx += sw + 8
        if item.get("sale_status") == "sold":
            dur = str(item.get("duration_text") or "").strip()
            sold_lbl = f"疑似已售·{dur}" if dur else "疑似已售"
            max_slw = max(84, px0 - mx - 14)
            while len(sold_lbl) > 5 and _text_width(draw, sold_lbl, font_mod_tag) + 18 > max_slw:
                sold_lbl = sold_lbl[:-2] + "…"
            slw, _ = _draw_pill(
                draw,
                mx,
                meta_y,
                sold_lbl,
                font_mod_tag,
                bg=(24, 58, 44),
                fg=(118, 245, 186),
                border=(62, 184, 128),
                pad_x=8,
                pad_y=2,
                radius=5,
            )
            mx += slw + 8

        method = str(item.get("method") or "市集上架")
        when = format_listing_time(item.get("indexed"))
        meta_limit = (px0 - 10) if price_sub else (cx1 - 18)
        avail_meta_w = meta_limit - mx
        if avail_meta_w >= 55:
            meta_text = f"{method}  ·  {when}"
            if _text_width(draw, meta_text, font_meta) > avail_meta_w:
                meta_text = when
            if _text_width(draw, meta_text, font_meta) <= avail_meta_w:
                _draw_text_vcenter(draw, mx, meta_y, 22, meta_text, font_meta, TEXT_MUTED)

        # Row 3+: Mods list
        parsed_mods = layout["parsed_mods"]
        if parsed_mods:
            div_y = cy0 + (88 if not price_sub else 92)
            draw.line([(rx0, div_y), (cx1 - 18, div_y)], fill=DIVIDER_COLOR, width=1)
            mod_y = div_y + 10
            for cat_tag, tier_tag, wrapped_lines in parsed_mods:
                line_x = rx0
                line_color = TEXT_MOD_DEFAULT
                if cat_tag:
                    c_bg, c_fg, line_color = MOD_TAG_STYLES[cat_tag]
                    cw, _ = _draw_pill(
                        draw,
                        line_x,
                        mod_y,
                        cat_tag,
                        font_mod_tag,
                        bg=c_bg,
                        fg=c_fg,
                        pad_x=7,
                        pad_y=2,
                        radius=5,
                    )
                    line_x += cw + 7
                if tier_tag:
                    is_t1 = tier_tag in {"P1", "S1", "T1"}
                    tw, _ = _draw_pill(
                        draw,
                        line_x,
                        mod_y,
                        tier_tag,
                        font_mod_tag,
                        bg=(58, 46, 18) if is_t1 else (36, 43, 58),
                        fg=(248, 206, 96) if is_t1 else (182, 194, 216),
                        border=(148, 118, 42) if is_t1 else None,
                        pad_x=7,
                        pad_y=2,
                        radius=5,
                    )
                    line_x += tw + 8
                if not cat_tag and not tier_tag:
                    draw.ellipse(
                        [line_x + 2, mod_y + 8, line_x + 8, mod_y + 14],
                        fill=(110, 142, 204),
                    )
                    line_x += 16

                for idx_l, text_line in enumerate(wrapped_lines):
                    _draw_text_vcenter(
                        draw,
                        line_x,
                        mod_y + idx_l * 24,
                        22,
                        text_line,
                        font_mod,
                        line_color,
                    )
                mod_y += max(26, len(wrapped_lines) * 24 + 4)

        curr_y = cy1 + CARD_GAP

    # 3. Optional hidden items banner
    if hidden_count > 0:
        bx0, by0 = OUTER_PAD, curr_y
        bx1, by1 = CARD_WIDTH - OUTER_PAD, curr_y + hidden_banner_h
        draw.rounded_rectangle(
            [bx0, by0, bx1, by1],
            radius=10,
            fill=(28, 26, 22),
            outline=(118, 94, 46),
            width=1,
        )
        note = f"另有 {hidden_count} 件新上架已折叠，发送 /市集最近 查看更多，或点击下方链接直达市集"
        _draw_text_vcenter(draw, bx0 + 16, by0, hidden_banner_h, note, font_meta, TEXT_GOLD)
        curr_y = by1 + 12

    # 4. Footer
    now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    footer_left = f"PoE2 主播市集监控 · {server_label}官方市集数据（点击下方链接直达市集）"
    footer_right = now_str
    rw = _text_width(draw, footer_right, font_footer)
    draw.text((OUTER_PAD + 4, total_h - footer_h + 6), footer_left, font=font_footer, fill=(104, 114, 134))
    draw.text((CARD_WIDTH - OUTER_PAD - rw - 4, total_h - footer_h + 6), footer_right, font=font_footer, fill=(104, 114, 134))

    out_buf = io.BytesIO()
    canvas.convert("RGB").save(out_buf, format="PNG", optimize=True)
    return out_buf.getvalue()
