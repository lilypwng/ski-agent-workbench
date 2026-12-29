from __future__ import annotations

import re
from typing import Any

LEAK_PATTERNS = [
    re.compile(r"\bA\+D\b", re.IGNORECASE | re.ASCII),
    re.compile(r"\bB\+C\b", re.IGNORECASE | re.ASCII),
    re.compile(r"\bA\+C\b", re.IGNORECASE | re.ASCII),
    re.compile(r"产品\s?[ABCD]", re.IGNORECASE),
    re.compile(r"内部渠道"),
    re.compile(r"[ABCD]\s?渠道"),
]

RISK_WORDS = [
    "私我",
    "私信我",
    "加V",
    "加v",
    "VX",
    "vx",
    "微信",
    "威信",
    "卖票",
    "转账",
    "代购",
]

AD_BANNED_WORDS = [
    "房态",
    "保证有房",
    "官方授权",
    "官方合作",
    "最低价",
    "全网第一",
    "老铁们",
    "老炮儿",
    "真香",
    "心态崩了",
    "Logo",
    "LOGO",
    "雪场酒店",
    "酒票打包",
    "酒店打包",
    "酒店套餐",
    "单订酒店",
]

REQUIRED_DISCLAIMER = "具体以实时报价和余位为准"
XHS_TITLE_MAX_LEN = 20
DISCOUNT_CLAIM_RE = re.compile(r"(低至\s*[56五六]\s*折|[56五六]\s*折左右|[56五六]\s*折起)")


def inspect_text(text: str = "", *, title: str = "", platform: str = "") -> dict[str, Any]:
    """Scan outward-facing copy for leaks, risk words, banned words, <=20-char XHS title, and conditional disclaimer."""
    content = text or ""
    leaks: list[str] = []
    for pattern in LEAK_PATTERNS:
        m = pattern.search(content)
        if m:
            leaks.append(m.group(0))
    risks = [w for w in RISK_WORDS if w in content]
    ad_banned = [w for w in AD_BANNED_WORDS if w in content]
    mentions_discount = bool(DISCOUNT_CLAIM_RE.search(content))
    needs_disclaimer = (platform == "xianyu") or mentions_discount
    has_disclaimer = (REQUIRED_DISCLAIMER in content) or ("具体以实时报价为准" in content) or (not needs_disclaimer)
    clean_title = title.strip()
    title_len = len(clean_title)
    title_too_long = (platform == "xhs" and title_len > XHS_TITLE_MAX_LEN) if clean_title else False
    ok = not leaks and not risks and not ad_banned and has_disclaimer and not title_too_long
    return {
        "ok": ok,
        "leaks": leaks,
        "risks": risks,
        "adBanned": ad_banned,
        "hasDisclaimer": has_disclaimer,
        "needsDisclaimer": needs_disclaimer,
        "titleLen": title_len,
        "titleTooLong": title_too_long,
    }
