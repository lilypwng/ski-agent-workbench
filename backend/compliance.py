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

REQUIRED_DISCLAIMER = "具体以实时报价和房态为准"


def inspect_text(text: str = "") -> dict[str, Any]:
    """Scan outward-facing copy for internal code leaks, risk words, banned words, and required disclaimer."""
    content = text or ""
    leaks: list[str] = []
    for pattern in LEAK_PATTERNS:
        m = pattern.search(content)
        if m:
            leaks.append(m.group(0))
    risks = [w for w in RISK_WORDS if w in content]
    ad_banned = [w for w in AD_BANNED_WORDS if w in content]
    has_disclaimer = REQUIRED_DISCLAIMER in content
    ok = not leaks and not risks and not ad_banned and has_disclaimer
    return {
        "ok": ok,
        "leaks": leaks,
        "risks": risks,
        "adBanned": ad_banned,
        "hasDisclaimer": has_disclaimer,
    }
