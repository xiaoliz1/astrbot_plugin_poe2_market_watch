"""Built-in PoE2 streamer directory (Twitch URL & crafting specialty)."""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

_TWITCH_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{2,40}$")


def normalize_twitch_url(raw: object) -> str:
    """Validate and normalize a Twitch / channel URL (prevent javascript:/data: XSS)."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if _TWITCH_HANDLE_RE.fullmatch(text):
        return f"https://www.twitch.tv/{text}"
    if text.startswith("twitch.tv/") or text.startswith("www.twitch.tv/"):
        text = "https://" + text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return text[:200]


def build_poeninja_profile_url(account: str, *, region: str = "international") -> str:
    """Build a direct poe.ninja PoE2 profile/builds URL from ``Account#1234``."""
    if str(region or "international").strip().casefold() == "cn":
        return ""
    raw = str(account or "").strip()
    if "#" not in raw:
        return ""
    name, disc = raw.rsplit("#", 1)
    name = name.strip()
    disc = disc.strip()
    if not name or not disc:
        return ""
    return f"https://poe.ninja/poe2/profile/{quote(name, safe='')}-{quote(disc, safe='')}"


# Canonical key: lowercase PoE2 account name (`account#1234`) -> (twitch_url, specialty)
KNOWN_STREAMER_PROFILES: dict[str, tuple[str, str]] = {
    # --- 核心专职做装 / 藏身处战神 / 镜子店大佬 ---
    "belton#3929": (
        "https://www.twitch.tv/beltonpoe",
        "顶级镜子装、高价法杖/箭袋/珠宝数学做装",
    ),
    "twitchtvspicysushi#7614": (
        "https://www.twitch.tv/spicysushi_poe",
        "镜子装制作、The Settle Shop 镜子店主理人",
    ),
    "dawer45#7444": (
        "https://www.twitch.tv/asaveq",
        "SaVeQ｜高阶/镜子级法杖、戒指、项链、护甲利润做装",
    ),
    "xthefarmerx#5994": (
        "https://www.twitch.tv/xthefarmerx",
        "纯藏身处「从零到镜子」挑战、利润做装教学",
    ),
    "lolcohol#4777": (
        "https://www.twitch.tv/lolcohol",
        "系统化做装方法论、热门 BD 装备批量制作",
    ),
    "mazbro#8806": (
        "https://www.twitch.tv/mazbro",
        "高价值装备制作、毕业装教程与市集出货",
    ),
    "subtractem#5924": (
        "https://www.twitch.tv/subtractem",
        "市集经济策略、中高端 BD 装备制作",
    ),
    "kisun33#7777": (
        "https://www.twitch.tv/kisun33",
        "Keyson｜毕业法杖利润做装大佬（单季做杖千 D 级）",
    ),
    "nutellakeks#0252": (
        "https://www.twitch.tv/nutelllakeks",
        "Sami｜PoE2Craft 首页认证顶级佣金与镜子装制作手",
    ),
    "elektrolight#5040": (
        "https://www.twitch.tv/elektropoe",
        "Elektro｜纯 Profit Crafting Only 藏身处利润做装",
    ),
    "zahduk#0615": (
        "https://www.twitch.tv/zahduk",
        "藏身处战神、PoE2 利润做装倒卖滚雪球",
    ),
    "christophermoltisanti#0302": (
        "https://www.twitch.tv/787prada",
        "787prada｜The Settle Shop PoE2 镜子店挂名主力（Abyssal Lich 飞矛等镜子装）",
    ),
    "singleton#9720": (
        "https://thesettle.shop/poe2",
        "The Settle Shop PoE2 镜子店挂名（+1全法术70%品质裂隙戒指）",
    ),
    "jenebu#4995": (
        "https://forbiddentrove.com/poe2",
        "TFT Mirror Shop 官方统一镜子托管/接单主号（@Il_Nam）",
    ),
    "marcarrian#4714": (
        "https://forbiddentrove.com/poe2",
        "TFT PoE2 镜子店挂名大佬（12件镜子装：箭袋/法杖/项链/戒指/权杖）",
    ),
    "poogf02#7956": (
        "https://www.twitch.tv/poogf01",
        "老匹/PoogF｜华语圈 & Settle Shop 合作镜子装制作者",
    ),
    "devilcatwith2cats#1536": (
        "https://www.twitch.tv/devilcatwith2cat",
        "恶魔猫｜华语国际服重度做装大师教学主播",
    ),
    "zen0224#5766": (
        "https://www.twitch.tv/zen_m",
        "Zen_M｜法系/法杖/珠宝利润做装、Maxroll 经济作者",
    ),
    "krymon93#7633": (
        "https://www.twitch.tv/elesshar",
        "Elesshar｜老牌专职做装主播、利润做装配方表作者",
    ),
    "poeguy007#2677": (
        "https://www.twitch.tv/poeguy007",
        "中低成本高周转批量利润做装卖货",
    ),
    "imjustanthony#2254": (
        "https://www.twitch.tv/imjustanthony_",
        "PoE2Craft 认证做装主播、高端毕业装制作",
    ),
    "achillesmele#7288": (
        "https://www.twitch.tv/achillesmele",
        "直播从零打造镜子装与社区零手续费镜子服务",
    ),
    "aryyztwitchtv#6560": (
        "https://www.twitch.tv/aryyz",
        "Aryzz｜The Settle Shop 合作镜子做装主播",
    ),
    "shadybroker#3592": (
        "https://www.twitch.tv/shadybroker",
        "The Settle Shop 合作藏身处倒爷/高端做装",
    ),
    "critmedin#6752": (
        "https://www.twitch.tv/critmedin",
        "The Settle Shop 合作高造价极限装备制作",
    ),
    "redviles#5196": (
        "https://www.twitch.tv/redviles",
        "The Settle Shop 合作高阶做装与刷金策略",
    ),
    "mr9livestwitch#0687": (
        "https://www.twitch.tv/mr9lives",
        "The Settle Shop 合作镜子/高价装备主播",
    ),
    "tarekis#5639": (
        "https://www.twitch.tv/tarekis",
        "The Settle Shop 合作极限毕业装制作主播",
    ),
    "pouleeet#7134": (
        "https://www.twitch.tv/zeeboub",
        "Zeeboub｜The Settle Shop 合作法系极限做装",
    ),
    "youngkprod#8662": (
        "https://www.youtube.com/@YoungKProd",
        "PoE2 高利润分步做装卖货（鞋/饰品/毕业装）",
    ),
    "pathofky#0288": (
        "https://www.twitch.tv/pathofky",
        "PoE2Craft 社区认证做装主播",
    ),
    "evening#0277": (
        "https://www.twitch.tv/pathofevening",
        "Path of Evening｜老牌藏身处利润做装博主",
    ),
    "tijolinhopray#4121": (
        "https://www.twitch.tv/tijolinhopray",
        "Tio_Hideout｜藏身处战神、专攻市集做装",
    ),
    "allie#7385": (
        "https://www.twitch.tv/allliee_",
        "Allie｜经济流 & 藏身处利润做装策略主播",
    ),
    "1_mana_left#5237": (
        "https://www.twitch.tv/onemanaleft",
        "Connor｜顶级高造价叠属性/叠蓝毕业装制作",
    ),
    "hewetty#4383": (
        "https://www.twitch.tv/misosoup",
        "MisoxShiru｜PoE2Craft 社区认证做装主播",
    ),
    "cal1gvla#6448": (
        "https://www.twitch.tv/deadrabb1t",
        "DEADRABB1T｜PoE2Craft 社区认证做装主播",
    ),
    "cutedog_#0896": (
        "https://www.twitch.tv/cutedog_",
        "超高投入造车、赌装与高端装备常客",
    ),
    "moulei#1476": (
        "https://www.twitch.tv/moulei",
        "某雷｜华语国际服硬核刷图与做装主播",
    ),
    "imbotasher_femenist#1983": (
        "https://www.twitch.tv/ckaiba9",
        "ckaiba9｜俄语区高阶做装与镜子级 BD 大佬",
    ),
    # --- 热门综合 / BD / 高端打宝主播 ---
    "fubgun#1755": (
        "https://www.twitch.tv/fubgun",
        "顶级速刷/弓箭/热门 Meta BD 及配套毕业做装",
    ),
    "empyrian#4298": (
        "https://www.twitch.tv/empyriangaming",
        "团队超高投入打宝、天价装备与赛季经济测试",
    ),
    "ghazzy#0404": (
        "https://www.twitch.tv/ghazzytv",
        "召唤流派权威、召唤杖/头盔等毕业装制作",
    ),
    "captainlance9#7822": (
        "https://www.twitch.tv/captainlance9",
        "硬核机制开发、高造价 ES/叠属性装备制作",
    ),
    "snoobae85#3311": (
        "https://www.twitch.tv/snoobae85",
        "高频刷图打宝策略、弓/猎手系高价装备",
    ),
    "crouching_tuna#1733": (
        "https://www.twitch.tv/crouching_tuna",
        "Maxroll 核心攻略作者、热门 BD 进阶做装",
    ),
    "ruerue#0023": (
        "https://www.twitch.tv/ruetoo",
        "猫哥/Ruetoo｜顶级 BD 构筑大师、高性价比毕业装备",
    ),
    "zizaran#6796": (
        "https://www.twitch.tv/zizaran",
        "知名开荒/HC 大主播、通用做装与开荒教学",
    ),
    "palsteron#4374": (
        "https://www.twitch.tv/palsteron",
        "Maxroll 热门 BD 与中后期毕业装备制作",
    ),
    "jezie#4328": (
        "https://www.twitch.tv/jungroan",
        "Jungroan｜强力机制 BD 研发与速通高端装备",
    ),
    "balormage#1553": (
        "https://www.twitch.tv/balormage",
        "召唤/法系 BD 与稳健做装教学",
    ),
    "jorgo44#6873": (
        "https://www.twitch.tv/jorgen_gaming",
        "Jorgen｜硬核近战/护甲流派毕业装备制作",
    ),
    "mbxtreme#1392": (
        "https://www.twitch.tv/mbxtreme",
        "高投入赌装、机制测试与中高端装备制作",
    ),
    "kobeblackmambattv#1884": (
        "https://www.twitch.tv/kobeblackmamba",
        "高频刷图与高速成型高端 BD 装备",
    ),
    "exiledcat9#3162": (
        "https://www.youtube.com/@ExiledCat",
        "从零开荒与预算毕业装制作记录",
    ),
    "alkaizerx#7789": (
        "https://www.twitch.tv/alkaizerx",
        "硬核近战/战士系高阶武器护甲打造",
    ),
    "pohx#1588": (
        "https://www.twitch.tv/pohx",
        "知名专项 BD 大师与系统化做装指南",
    ),
}

# Secondary alias fallback (lowercase alias -> canonical account key)
_ALIAS_TO_ACCOUNT: dict[str, str] = {
    "belton": "belton#3929",
    "spicysushi": "twitchtvspicysushi#7614",
    "saveq": "dawer45#7444",
    "asaveq": "dawer45#7444",
    "farmer": "xthefarmerx#5994",
    "xthefarmerx": "xthefarmerx#5994",
    "lolcohol": "lolcohol#4777",
    "mazbro": "mazbro#8806",
    "subtractem": "subtractem#5924",
    "keyson": "kisun33#7777",
    "keysonlive": "kisun33#7777",
    "sami": "nutellakeks#0252",
    "stillsanesami": "nutellakeks#0252",
    "elektro": "elektrolight#5040",
    "elektropoe": "elektrolight#5040",
    "zahduk": "zahduk#0615",
    "787prada": "christophermoltisanti#0302",
    "singleton": "singleton#9720",
    "jenebu": "jenebu#4995",
    "tft": "jenebu#4995",
    "tft总店": "jenebu#4995",
    "marcarrian": "marcarrian#4714",
    "老匹": "poogf02#7956",
    "老匹poogf": "poogf02#7956",
    "poogf": "poogf02#7956",
    "恶魔猫": "devilcatwith2cats#1536",
    "惡魔貓": "devilcatwith2cats#1536",
    "zen_m": "zen0224#5766",
    "elesshar": "krymon93#7633",
    "poeguy": "poeguy007#2677",
    "anthony": "imjustanthony#2254",
    "imjustanthony": "imjustanthony#2254",
    "achilles": "achillesmele#7288",
    "aryzz": "aryyztwitchtv#6560",
    "shadybroker": "shadybroker#3592",
    "critmedin": "critmedin#6752",
    "redviles": "redviles#5196",
    "mr9lives": "mr9livestwitch#0687",
    "tarekis": "tarekis#5639",
    "zeeboub": "pouleeet#7134",
    "youngkprod": "youngkprod#8662",
    "pathofky": "pathofky#0288",
    "evening": "evening#0277",
    "tiohideout": "tijolinhopray#4121",
    "allie": "allie#7385",
    "connor": "1_mana_left#5237",
    "onemanaleft": "1_mana_left#5237",
    "misoxshiru": "hewetty#4383",
    "deadrabb1t": "cal1gvla#6448",
    "cutedog": "cutedog_#0896",
    "某雷": "moulei#1476",
    "fubgun": "fubgun#1755",
    "empy": "empyrian#4298",
    "ghazzy": "ghazzy#0404",
    "lance": "captainlance9#7822",
    "snoobae": "snoobae85#3311",
    "tuna": "crouching_tuna#1733",
    "猫哥": "ruerue#0023",
    "ruetoo": "ruerue#0023",
}


def lookup_streamer_profile(account: str, alias: str = "") -> tuple[str, str]:
    """Return ``(twitch_url, specialty)`` for a known streamer, or ``("", "")``."""
    acc_key = str(account or "").strip().casefold()
    if acc_key in KNOWN_STREAMER_PROFILES:
        return KNOWN_STREAMER_PROFILES[acc_key]
    alias_key = str(alias or "").strip().casefold()
    if alias_key:
        mapped = _ALIAS_TO_ACCOUNT.get(alias_key)
        if mapped and mapped in KNOWN_STREAMER_PROFILES:
            return KNOWN_STREAMER_PROFILES[mapped]
    return "", ""
