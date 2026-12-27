from __future__ import annotations

import argparse
import logging
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "data" / "intel" / "raw_screenshots"
UPLOAD_DIR = BASE_DIR / "data" / "uploads"
LOG_PATH = BASE_DIR / "data" / "intel" / "cover_capture.log"

RAW_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("auto_cover")

RESORT_TICKET_URLS: dict[str, tuple[str, str]] = {
    "vail": ("Vail", "https://www.vail.com/plan-your-trip/lift-access/tickets.aspx"),
    "heavenly": ("Heavenly", "https://www.skiheavenly.com/plan-your-trip/lift-access/tickets.aspx"),
    "whistler": ("Whistler Blackcomb", "https://www.whistlerblackcomb.com/plan-your-trip/lift-access/tickets.aspx"),
    "breckenridge": ("Breckenridge", "https://www.breckenridge.com/plan-your-trip/lift-access/tickets.aspx"),
    "beaver-creek": ("Beaver Creek", "https://www.beavercreek.com/plan-your-trip/lift-access/tickets.aspx"),
    "park-city": ("Park City", "https://www.parkcitymountain.com/plan-your-trip/lift-access/tickets.aspx"),
    "keystone": ("Keystone", "https://www.keystoneresort.com/plan-your-trip/lift-access/tickets.aspx"),
    "northstar": ("Northstar", "https://www.northstarcalifornia.com/plan-your-trip/lift-access/tickets.aspx"),
    "kirkwood": ("Kirkwood", "https://www.kirkwood.com/plan-your-trip/lift-access/tickets.aspx"),
    "crested-butte": ("Crested Butte", "https://www.skicrestedbutte.com/plan-your-trip/lift-access/tickets.aspx"),
    "stowe": ("Stowe", "https://www.stowe.com/plan-your-trip/lift-access/tickets.aspx"),
}

ANTIBOT_MARKERS = (
    "access denied",
    "you don't have permission to access",
    "verify you are human",
    "checking your browser",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "attention required! | cloudflare",
)

# Clean Regular/Medium/Bold Chinese sans-serif fonts across Windows, Linux (GitHub Actions), and macOS
FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\Deng.ttf"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
]

MARKUP_RED = (240, 68, 78)  # #F0444E
DEFAULT_NOTE = "圣诞周千万别硬买\n！！！"


@dataclass
class CaptureResult:
    ok: bool
    raw_path: Path | None = None
    price_boxes_norm: list[tuple[float, float, float, float]] = field(default_factory=list)
    detected_prices: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def price_box_norm(self) -> tuple[float, float, float, float] | None:
        return self.price_boxes_norm[0] if self.price_boxes_norm else None


def _resolve_resort(key: str) -> tuple[str, str, str]:
    raw_lower = key.strip().lower()
    slug = raw_lower.replace(" ", "-")
    if slug in RESORT_TICKET_URLS:
        name, url = RESORT_TICKET_URLS[slug]
        return slug, name, url
    for k, (name, url) in RESORT_TICKET_URLS.items():
        if slug in name.lower() or slug in k or k in slug or name.lower() in raw_lower:
            return k, name, url
    raise ValueError(f"未知雪场 '{key}'，支持：{', '.join(RESORT_TICKET_URLS.keys())}")


def _format_us_date(iso_date: str) -> str:
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    return dt.strftime("%m/%d/%Y")


def _load_sans_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


# =========================================================================
# MODULE 1: PLAYWRIGHT OFFICIAL LIFT TICKETS SCREENSHOT CAPTURE
# =========================================================================

def capture_ticket_price_card(
    resort_key: str,
    target_date: str,
    raw_output_path: Path,
    headed: bool = False,
    timeout_ms: int = 35000,
) -> CaptureResult:
    """
    Launch browser to capture the real Lift Tickets price card from the official resort page.
    Detects up to 2 primary (non-strikethrough) ticket prices (e.g., Adult & Child).
    Never fabricates data; on anti-bot/load failure logs & signals '需手动补图'.
    """
    try:
        from playwright.sync_api import TimeoutError as PwTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        msg = f"Playwright 未安装（{exc}），需手动补图"
        logger.error(msg)
        return CaptureResult(ok=False, reason=msg)

    slug, resort_name, base_url = _resolve_resort(resort_key)
    us_date = _format_us_date(target_date)
    target_url = f"{base_url}?startDate={us_date}&numberOfDays=1"
    logger.info("开始抓取官网票价截图: resort=%s date=%s url=%s headed=%s", resort_name, target_date, target_url, headed)

    with sync_playwright() as p:
        browser = None
        last_launch_err: Exception | None = None
        for launch_kwargs in (
            {"channel": "chrome", "headless": not headed},
            {"channel": "msedge", "headless": not headed},
            {"headless": not headed},
        ):
            try:
                browser = p.chromium.launch(
                    **launch_kwargs,
                    args=["--disable-blink-features=AutomationControlled"],
                )
                break
            except Exception as exc:
                last_launch_err = exc
                continue

        if browser is None:
            reason = f"无法启动浏览器（{last_launch_err}），需手动补图"
            logger.error(reason)
            return CaptureResult(ok=False, reason=reason)

        context = browser.new_context(
            viewport={"width": 1280, "height": 1600},
            device_scale_factor=2,
            locale="en-US",
            timezone_id="America/Denver",
        )
        page = context.new_page()

        try:
            response = page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
            status = response.status if response else 0
            page.wait_for_timeout(3500)

            body_text = (page.inner_text("body") or "").strip()
            low_body = body_text.lower()
            if status in (403, 429, 503) or any(m in low_body for m in ANTIBOT_MARKERS):
                reason = f"{resort_name} 官网触发反爬/访问限制 (HTTP {status})，需手动补图"
                logger.error("%s | url=%s | snippet=%s", reason, target_url, body_text[:180].replace("\n", " "))
                print(f"⚠️ [需手动补图] {reason}")
                return CaptureResult(ok=False, reason=reason)

            for cookie_sel in ("#onetrust-accept-btn-handler", "button:has-text('Accept All')", "button:has-text('Accept')"):
                try:
                    btn = page.locator(cookie_sel).first
                    if btn.is_visible(timeout=1200):
                        btn.click(timeout=1500)
                        page.wait_for_timeout(600)
                        break
                except Exception:
                    pass

            try:
                page.wait_for_function(
                    """() => {
                        const txt = document.body.innerText || '';
                        return /\\$\\s?\\d{2,4}/.test(txt) && /(number of days|add to cart|adult|lift ticket|first day)/i.test(txt);
                    }""",
                    timeout=min(timeout_ms, 22000),
                )
                page.wait_for_timeout(2000)
            except PwTimeoutError:
                reason = f"{resort_name} 价格组件加载超时或页面无实时票价数据，需手动补图"
                logger.error("%s | url=%s", reason, target_url)
                print(f"⚠️ [需手动补图] {reason}")
                return CaptureResult(ok=False, reason=reason)

            try:
                one_day_btn = page.locator("button:has-text('1'), [role='button']:has-text('1')").filter(
                    has_text=re.compile(r"^\s*1\s*$")
                ).first
                if one_day_btn.is_visible(timeout=1500):
                    one_day_btn.click(timeout=1500)
                    page.wait_for_timeout(1200)
            except Exception:
                pass

            page.evaluate(
                """() => {
                    document.querySelectorAll(
                        'header, nav, .header, .site-header, [class*="global-nav"], [class*="navbar"], ' +
                        'img[alt*="epic" i], img[alt*="vail" i], [class*="logo" i], svg[aria-label*="logo" i]'
                    ).forEach(el => {
                        el.style.visibility = 'hidden';
                    });
                }"""
            )

            found_card = page.evaluate(
                """() => {
                    const candidates = [];
                    const all = Array.from(document.querySelectorAll('div, section, form, article'));
                    for (const el of all) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width < 280 || rect.width > 760 || rect.height < 280 || rect.height > 1250) continue;
                        const txt = (el.innerText || '');
                        if (!/\\$\\s?\\d{2,4}/.test(txt)) continue;
                        let score = 0;
                        if (/first day/i.test(txt)) score += 3;
                        if (/number of days/i.test(txt)) score += 3;
                        if (/adult/i.test(txt)) score += 2;
                        if (/add to cart|buy now/i.test(txt)) score += 3;
                        if (/total/i.test(txt)) score += 2;
                        if (score >= 5) {
                            candidates.push({ el, area: rect.width * rect.height, score });
                        }
                    }
                    if (!candidates.length) return false;
                    candidates.sort((a, b) => (b.score - a.score) || (a.area - b.area));
                    const chosen = candidates[0];
                    chosen.el.setAttribute('data-ski-target-card', '1');
                    chosen.el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
                    return true;
                }"""
            )

            if not found_card:
                reason = f"{resort_name} 未定位到干净的票价卡片区域，需手动补图"
                logger.error("%s | url=%s", reason, target_url)
                print(f"⚠️ [需手动补图] {reason}")
                return CaptureResult(ok=False, reason=reason)

            card_loc = page.locator('[data-ski-target-card="1"]').first
            card_loc.scroll_into_view_if_needed()
            page.wait_for_timeout(500)

            locator_info = page.evaluate(
                """() => {
                    const chosen = document.querySelector('[data-ski-target-card="1"]');
                    if (!chosen) return null;
                    const priceRegex = /^\\$\\s?\\d{2,4}(?:\\.\\d{2})?(?:\\s*(?:CAD|USD))?$/i;
                    const cardRect = chosen.getBoundingClientRect();
                    const priceBoxes = [];
                    const priceTexts = [];
                    const leaves = Array.from(chosen.querySelectorAll('span, div, p, strong, b, h2, h3, h4'));
                    for (const node of leaves) {
                        if (node.closest('del, s')) continue;
                        const style = window.getComputedStyle(node);
                        if ((style.textDecorationLine || '').includes('line-through')) continue;
                        const t = (node.innerText || '').trim();
                        if (!priceRegex.test(t)) continue;
                        const r = node.getBoundingClientRect();
                        if (r.width <= 10 || r.height <= 10 || r.width >= cardRect.width * 0.6) continue;
                        if ((r.y - cardRect.y) > cardRect.height * 0.66 && priceBoxes.length >= 1) continue;
                        const isDuplicateRow = priceBoxes.some(b => Math.abs(b.y - r.y) < 18);
                        if (isDuplicateRow) continue;
                        priceBoxes.push({ x: r.x, y: r.y, width: r.width, height: r.height });
                        priceTexts.push(t);
                        if (priceBoxes.length >= 2) break;
                    }
                    return {
                        card: { x: cardRect.x, y: cardRect.y, width: cardRect.width, height: cardRect.height },
                        prices: priceBoxes,
                        priceTexts
                    };
                }"""
            )

            card = locator_info["card"]
            raw_output_path.parent.mkdir(parents=True, exist_ok=True)
            card_loc.screenshot(path=str(raw_output_path))

            price_boxes_norm: list[tuple[float, float, float, float]] = []
            for pr in locator_info.get("prices") or []:
                if card["width"] > 0 and card["height"] > 0:
                    x0 = max(0.0, (float(pr["x"]) - float(card["x"])) / float(card["width"]))
                    y0 = max(0.0, (float(pr["y"]) - float(card["y"])) / float(card["height"]))
                    x1 = min(1.0, (float(pr["x"]) + float(pr["width"]) - float(card["x"])) / float(card["width"]))
                    y1 = min(1.0, (float(pr["y"]) + float(pr["height"]) - float(card["y"])) / float(card["height"]))
                    price_boxes_norm.append((round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)))

            price_texts = locator_info.get("priceTexts") or []
            logger.info("官网截图成功: path=%s prices=%s boxes=%s", raw_output_path, price_texts, price_boxes_norm)
            return CaptureResult(
                ok=True,
                raw_path=raw_output_path,
                price_boxes_norm=price_boxes_norm,
                detected_prices=price_texts,
            )
        except Exception as exc:
            reason = f"{resort_name} 页面抓取异常（{exc}），需手动补图"
            logger.exception(reason)
            print(f"⚠️ [需手动补图] {reason}")
            return CaptureResult(ok=False, reason=reason)
        finally:
            context.close()
            browser.close()


# =========================================================================
# MODULE 2: NATIVE IN-SCREENSHOT RED-BOX & STRAIGHT-ARROW MARKUP COMPOSER
# =========================================================================

def _draw_straight_arrow(
    overlay: Image.Image,
    p0: tuple[float, float],
    p1: tuple[float, float],
    color: tuple[int, int, int, int],
    width_px: int = 5,
    head_len: float = 28.0,
    head_width: float = 20.0,
) -> None:
    """Draw an anti-aliased straight arrow with a solid filled triangle head (Snipaste/WeChat style)."""
    scale = 4
    draw = ImageDraw.Draw(overlay)
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-3:
        return
    ux, uy = dx / length, dy / length
    px, py = -uy, ux

    # Stop shaft cleanly at the base of the arrowhead
    shaft_end = (
        (p1[0] - ux * (head_len * 0.85)) * scale,
        (p1[1] - uy * (head_len * 0.85)) * scale,
    )
    draw.line(
        [(p0[0] * scale, p0[1] * scale), shaft_end],
        fill=color,
        width=max(2, width_px * scale),
    )

    tip = (p1[0] * scale, p1[1] * scale)
    base_center = (p1[0] - ux * head_len, p1[1] - uy * head_len)
    half_w = head_width / 2.0
    left = ((base_center[0] + px * half_w) * scale, (base_center[1] + py * half_w) * scale)
    right = ((base_center[0] - px * half_w) * scale, (base_center[1] - py * half_w) * scale)
    draw.polygon([tip, left, right], fill=color)


def compose_redbox_cover(
    raw_image_path: Path,
    output_path: Path,
    note_text: str = DEFAULT_NOTE,
    price_boxes_norm: list[tuple[float, float, float, float]] | None = None,
    text_pos_norm: tuple[float, float] | None = None,
    show_arrow: bool = True,
) -> Path:
    """
    Render crisp red box(es), straight red arrows, and clean red annotation text
    strictly INSIDE the captured screenshot itself (matching reference images).
    """
    raw_img = Image.open(raw_image_path).convert("RGB")
    if raw_img.width < 900:
        scale_up = 960.0 / raw_img.width
        new_w = 960
        new_h = max(1, int(round(raw_img.height * scale_up)))
        canvas = raw_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    else:
        canvas = raw_img.copy()

    W, H = canvas.size
    boxes_norm = list(price_boxes_norm or [])
    if not boxes_norm:
        boxes_norm = [(0.067, 0.411, 0.183, 0.439)]

    # Convert normalized boxes to pixel coords clamped strictly inside screenshot
    pad_x = max(8, round(W * 0.015))
    pad_y_top = max(5, round(H * 0.005))
    pad_y_bottom = max(4, round(H * 0.004))
    stroke_w = max(4, round(W * 0.0082))

    px_boxes: list[tuple[int, int, int, int]] = []
    for nx0, ny0, nx1, ny1 in boxes_norm[:2]:
        bx0 = max(4, min(W - 12, int(round(nx0 * W)) - pad_x))
        by0 = max(4, min(H - 12, int(round(ny0 * H)) - pad_y_top))
        bx1 = max(bx0 + 12, min(W - 4, int(round(nx1 * W)) + pad_x))
        by1 = max(by0 + 12, min(H - 4, int(round(ny1 * H)) + pad_y_bottom))
        px_boxes.append((bx0, by0, bx1, by1))

    # Draw crisp solid red boxes on 4x supersampled RGBA overlay
    scale = 4
    overlay = Image.new("RGBA", (W * scale, H * scale), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    red_rgba = (*MARKUP_RED, 255)

    for bx0, by0, bx1, by1 in px_boxes:
        odraw.rectangle(
            [bx0 * scale, by0 * scale, bx1 * scale, by1 * scale],
            outline=red_rgba,
            width=stroke_w * scale,
        )

    # Measure & place annotation text strictly inside the screenshot
    clean_note = (note_text or DEFAULT_NOTE).replace("\\n", "\n").strip()
    font_size = max(28, round(W * 0.048))
    font = _load_sans_font(font_size)

    tmp_draw = ImageDraw.Draw(canvas)
    text_bbox = tmp_draw.multiline_textbbox((0, 0), clean_note, font=font, align="center", spacing=round(font_size * 0.18))
    tw = text_bbox[2] - text_bbox[0]
    th = text_bbox[3] - text_bbox[1]

    primary = px_boxes[0]
    primary_cx = (primary[0] + primary[2]) / 2.0

    if text_pos_norm is not None:
        tx_center = text_pos_norm[0] * W
        ty_center = text_pos_norm[1] * H
    elif primary_cx < W * 0.45:
        # Left-side ticket prices (e.g. Vail): clean whitespace above stepper, right of NUMBER OF TICKETS
        tx_center = W * 0.72
        ty_center = max(th / 2.0 + 16, primary[1] - H * 0.038)
    else:
        # Right-side prices (e.g. Order History): place text in clean whitespace near box
        tx_center = W * 0.78
        ty_center = min(H - th / 2.0 - 16, primary[3] + th / 2.0 + H * 0.03)

    # Clamp text center strictly inside screenshot bounds
    tx_center = max(tw / 2.0 + 16, min(W - tw / 2.0 - 16, tx_center))
    ty_center = max(th / 2.0 + 16, min(H - th / 2.0 - 16, ty_center))

    text_left = tx_center - tw / 2.0
    text_right = tx_center + tw / 2.0
    text_top = ty_center - th / 2.0
    text_bottom = ty_center + th / 2.0

    # Draw straight red arrows from boxes toward the annotation text without touching text
    if show_arrow:
        arrow_w = max(3, round(W * 0.0046))
        head_l = max(18.0, W * 0.032)
        head_w = max(13.0, W * 0.022)

        for idx, (bx0, by0, bx1, by1) in enumerate(px_boxes):
            box_cx = (bx0 + bx1) / 2.0
            if box_cx <= tx_center:
                start = (bx1 + 6.0, by0 + (by1 - by0) * 0.25)
                target_x = max(start[0] + 30.0, text_left - 18.0)
                target_y = min(text_bottom - 6.0, max(text_top + 10.0, ty_center + (idx * 24.0 - 8.0)))
            else:
                start = (bx0 - 6.0, by0 + (by1 - by0) * 0.25)
                target_x = min(start[0] - 30.0, text_right + 18.0)
                target_y = min(text_bottom - 6.0, max(text_top + 10.0, ty_center + (idx * 24.0 - 8.0)))

            _draw_straight_arrow(
                overlay,
                start,
                (target_x, target_y),
                color=red_rgba,
                width_px=arrow_w,
                head_len=head_l,
                head_width=head_w,
            )

    overlay_small = overlay.resize((W, H), Image.Resampling.LANCZOS)
    final_img = Image.alpha_composite(canvas.convert("RGBA"), overlay_small).convert("RGB")

    final_draw = ImageDraw.Draw(final_img)
    final_draw.multiline_text(
        (tx_center, ty_center),
        clean_note,
        font=font,
        fill=MARKUP_RED,
        anchor="mm",
        align="center",
        spacing=round(font_size * 0.18),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(output_path, format="PNG", optimize=True)
    logger.info("截图内极简红框封面合成完成: %s (%dx%d)", output_path, W, H)
    return output_path


# =========================================================================
# MODULE 3: WORKBENCH INTEGRATION (ATTACH COVER TO POST)
# =========================================================================

def upload_cover_to_workbench(
    cover_path: Path,
    api_base: str = "http://127.0.0.1:8000",
    token: str = "",
) -> str:
    """Upload local cover PNG to workbench /api/uploads (persists to Firestore on Cloud Run) and return its URL."""
    base = api_base.rstrip("/")
    headers = {"X-Ingest-Token": token.strip()} if token.strip() else {}
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        with cover_path.open("rb") as fh:
            resp = client.post(
                f"{base}/api/uploads",
                files={"file": (cover_path.name, fh, "image/png")},
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
            return str(data.get("url") or f"/uploads/{cover_path.name}")


def link_cover_to_workbench(
    cover_url: str,
    post_id: str | None = None,
    resort_name: str | None = None,
    api_base: str = "http://127.0.0.1:8000",
    token: str = "",
    cover_file_path: Path | None = None,
) -> dict[str, Any] | None:
    """Upload (when remote) and associate the generated cover image URL with a workbench post."""
    base = api_base.rstrip("/")
    headers = {"X-Ingest-Token": token.strip()} if token.strip() else {}

    def _pick_target(posts: list[dict[str, Any]]) -> dict[str, Any] | None:
        target: dict[str, Any] | None = None
        if post_id:
            target = next((p for p in posts if p.get("id") == post_id), None)
        if target is None and resort_name:
            rn = resort_name.lower()
            target = next(
                (
                    p
                    for p in posts
                    if p.get("platform") == "xhs"
                    and not p.get("claimedBy")
                    and rn in (p.get("resort") or "").lower()
                ),
                None,
            )
        return target

    try:
        final_cover_url = cover_url
        if cover_file_path is not None and cover_file_path.exists():
            final_cover_url = upload_cover_to_workbench(cover_file_path, api_base=base, token=token)

        with httpx.Client(timeout=20.0, trust_env=False) as client:
            resp = client.get(f"{base}/api/posts", headers=headers)
            resp.raise_for_status()
            target = _pick_target(resp.json())
            if target is None:
                logger.warning("未在工作台找到匹配帖子 (post_id=%s, resort=%s)，跳过自动关联。", post_id, resort_name)
                return None

            updated_payload = {**target, "coverImageUrl": final_cover_url}
            put_resp = client.put(
                f"{base}/api/posts/{target['id']}",
                json=updated_payload,
                headers=headers,
            )
            put_resp.raise_for_status()
            updated = put_resp.json()
            logger.info("已通过 HTTP 将封面 %s 关联至工作台帖子 %s (%s)", final_cover_url, updated["id"], updated["title"])
            return updated
    except httpx.RequestError as exc:
        if base.startswith("https://"):
            raise
        logger.info("工作台服务未运行 (%s)，切换为离线直写数据库关联封面...", exc)
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from backend.db import store

        store.init_and_seed()
        target = _pick_target(store.list_posts())
        if target is None:
            logger.warning("离线数据库中未找到匹配帖子 (post_id=%s, resort=%s)。", post_id, resort_name)
            return None
        updated = store.upsert_post({**target, "coverImageUrl": cover_url})
        logger.info("已离线直写封面 %s 关联至数据库帖子 %s (%s)", cover_url, updated["id"], updated["title"])
        return updated


def _parse_box(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    parts = [float(x.strip()) for x in raw.split(",")]
    if len(parts) != 4:
        raise ValueError("坐标格式必须为 4 个逗号分隔数字：x0,y0,x1,y1")
    return (parts[0], parts[1], parts[2], parts[3])


def main() -> int:
    import os

    parser = argparse.ArgumentParser(description="北美滑雪研究所｜官网票价自动截屏 + 截图内极简红框封面合成")
    parser.add_argument("--resort", required=True, help="雪场标识，例如 vail / heavenly / whistler")
    parser.add_argument("--date", default="2026-12-26", help="目标滑行日期 YYYY-MM-DD (默认 2026-12-26)")
    parser.add_argument("--note", default=None, help="截图内红字标注（支持 \\n 换行，默认：圣诞周千万别硬买\\n！！！）")
    parser.add_argument("--line1", default=None, help="兼容参数：标注第一行")
    parser.add_argument("--line2", default=None, help="兼容参数：标注第二行")
    parser.add_argument("--post-id", default=None, help="要关联的工作台帖子 ID")
    parser.add_argument("--headed", action="store_true", help="使用有界面浏览器模式运行")
    parser.add_argument("--manual-image", default=None, help="手动补图模式：直接传入本地原始官网截图路径")
    parser.add_argument("--box", default=None, help="红框1归一化坐标 x0,y0,x1,y1 (0..1)")
    parser.add_argument("--box2", default=None, help="红框2归一化坐标 x0,y0,x1,y1 (0..1)")
    parser.add_argument("--text-pos", default=None, help="红字中心归一化坐标 x,y (0..1)")
    parser.add_argument("--no-arrow", action="store_true", help="不绘制红色指示箭头（仅红框+红字）")
    parser.add_argument("--api-base", default=os.environ.get("WORKBENCH_URL", "http://127.0.0.1:8000"), help="工作台后端地址")
    parser.add_argument("--token", default=os.environ.get("WORKBENCH_INGEST_TOKEN", ""), help="云端工作台 X-Ingest-Token")
    parser.add_argument("--no-link", action="store_true", help="仅合成图片，不自动关联工作台帖子")
    args = parser.parse_args()

    slug, resort_name, _ = _resolve_resort(args.resort)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_path = RAW_DIR / f"{args.date}_{slug}_raw_{stamp}.png"

    if args.note is not None:
        note_text = args.note
    elif args.line1 or args.line2:
        note_text = "\n".join(x for x in (args.line1, args.line2) if x)
    else:
        note_text = DEFAULT_NOTE

    boxes_override: list[tuple[float, float, float, float]] = []
    b1 = _parse_box(args.box)
    b2 = _parse_box(args.box2)
    if b1:
        boxes_override.append(b1)
    if b2:
        boxes_override.append(b2)

    text_pos_norm: tuple[float, float] | None = None
    if args.text_pos:
        tp = [float(x.strip()) for x in args.text_pos.split(",")]
        if len(tp) != 2:
            raise ValueError("--text-pos 必须为 2 个逗号分隔数字：x,y")
        text_pos_norm = (tp[0], tp[1])

    if args.manual_image:
        manual_path = Path(args.manual_image)
        if not manual_path.exists():
            print(f"❌ 找不到手动截图文件：{manual_path}")
            return 1
        raw_path = manual_path
        boxes = boxes_override
    else:
        cap = capture_ticket_price_card(slug, args.date, raw_path, headed=args.headed)
        if not cap.ok or cap.raw_path is None:
            print(f"❌ 抓取未成功：{cap.reason}")
            print(f"📝 失败日志已写入：{LOG_PATH}")
            return 2
        boxes = boxes_override or cap.price_boxes_norm

    cover_filename = f"cover_{slug}_{args.date}_{stamp}.png"
    cover_path = UPLOAD_DIR / cover_filename
    compose_redbox_cover(
        raw_image_path=raw_path,
        output_path=cover_path,
        note_text=note_text,
        price_boxes_norm=boxes,
        text_pos_norm=text_pos_norm,
        show_arrow=not args.no_arrow,
    )

    cover_url = f"/uploads/{cover_filename}"
    print(f"✅ 封面图已生成：{cover_path}")
    print(f"🌐 工作台访问路径：{cover_url}")

    if not args.no_link:
        try:
            linked = link_cover_to_workbench(
                cover_url=cover_url,
                post_id=args.post_id,
                resort_name=resort_name,
                api_base=args.api_base,
                token=args.token,
                cover_file_path=cover_path,
            )
            if linked:
                print(f"🔗 已自动关联工作台帖子：{linked['id']} | {linked['title']}")
        except Exception as exc:
            logger.warning("关联工作台失败（图片已生成）：%s", exc)
            print(f"⚠️ 图片已保存，但关联工作台失败：{exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
