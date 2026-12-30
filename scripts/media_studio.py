from __future__ import annotations

import argparse
import json
import textwrap
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

BASE_DIR = Path(__file__).resolve().parent.parent
MEDIA_ROOT = BASE_DIR / "assets" / "media_library"
OWN_DIR = MEDIA_ROOT / "own_photos"
AI_DIR = MEDIA_ROOT / "ai_scenes"
STOCK_DIR = MEDIA_ROOT / "stock_cc0"
CARDS_DIR = MEDIA_ROOT / "info_cards"
COVERS_DIR = MEDIA_ROOT / "editorial_covers"

for _d in (OWN_DIR, AI_DIR, STOCK_DIR, CARDS_DIR, COVERS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\msyh.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ]
    )
    for fp in candidates:
        p = Path(fp)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit_crop(img: Image.Image, target_w: int = 1080, target_h: int = 1440) -> Image.Image:
    src = img.convert("RGB")
    sw, sh = src.size
    target_ratio = target_w / target_h
    src_ratio = sw / sh
    if src_ratio > target_ratio:
        new_w = int(sh * target_ratio)
        left = (sw - new_w) // 2
        src = src.crop((left, 0, left + new_w, sh))
    else:
        new_h = int(sw / target_ratio)
        top = (sh - new_h) // 2
        src = src.crop((0, top, sw, top + new_h))
    return src.resize((target_w, target_h), Image.Resampling.LANCZOS)


def compose_editorial_cover(
    photo_path: Path,
    output_path: Path,
    *,
    location_tag: str,
    headline_lines: list[str],
    subtitle: str = "",
    accent_color: tuple[int, int, int] = (255, 224, 92),
) -> Path:
    """
    Create a clean 3:4 Xiaohongshu photo cover (1080x1440) from any authentic photo
    (own photo / AI candid scene / CC0 stock photo) with zero brand logos and soft scrim typography.
    """
    canvas = _fit_crop(Image.open(photo_path), 1080, 1440).convert("RGBA")
    w, h = canvas.size

    # Bottom smooth gradient scrim for crisp legibility without tacky solid boxes
    scrim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    scrim_draw = ImageDraw.Draw(scrim)
    grad_top = int(h * 0.56)
    for y in range(grad_top, h):
        ratio = (y - grad_top) / max(1, (h - grad_top))
        alpha = int(205 * (ratio ** 1.35))
        scrim_draw.line([(0, y), (w, y)], fill=(10, 18, 30, alpha))

    # Subtle top gradient for location pill contrast
    for y in range(0, 170):
        ratio = 1.0 - (y / 170.0)
        alpha = int(90 * (ratio ** 1.4))
        scrim_draw.line([(0, y), (w, y)], fill=(10, 18, 30, alpha))

    canvas = Image.alpha_composite(canvas, scrim)
    draw = ImageDraw.Draw(canvas)

    # Top-left minimalist frosted pill badge
    pill_font = _load_font(34, bold=True)
    pill_text = location_tag.strip()
    if pill_text:
        bbox = draw.textbbox((0, 0), pill_text, font=pill_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        px, py = 56, 56
        pad_x, pad_y = 26, 14
        draw.rounded_rectangle(
            [px, py, px + tw + pad_x * 2, py + th + pad_y * 2],
            radius=28,
            fill=(15, 23, 42, 165),
            outline=(255, 255, 255, 90),
            width=2,
        )
        draw.text((px + pad_x, py + pad_y - 3), pill_text, font=pill_font, fill=(255, 255, 255, 250))

    # Bottom editorial typography (max 2 big lines + optional concise subtitle)
    title_font = _load_font(86, bold=True)
    sub_font = _load_font(36, bold=False)

    lines = [ln.strip() for ln in headline_lines if ln.strip()][:2]
    line_heights: list[int] = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=title_font)
        line_heights.append(bb[3] - bb[1])

    sub_h = 0
    if subtitle.strip():
        bb_s = draw.textbbox((0, 0), subtitle.strip(), font=sub_font)
        sub_h = (bb_s[3] - bb_s[1]) + 34

    total_block_h = sum(line_heights) + max(0, len(lines) - 1) * 24 + sub_h
    cur_y = h - 78 - total_block_h
    left_x = 60

    # Vertical accent bar next to headline
    draw.rounded_rectangle(
        [left_x - 20, cur_y + 8, left_x - 8, cur_y + sum(line_heights) + max(0, len(lines) - 1) * 24 + 4],
        radius=6,
        fill=(*accent_color, 245),
    )

    for idx, ln in enumerate(lines):
        fill_col = (*accent_color, 255) if idx == 0 else (255, 255, 255, 255)
        # Subtle shadow for razor-sharp readability
        draw.text((left_x + 3, cur_y + 4), ln, font=title_font, fill=(0, 0, 0, 140))
        draw.text((left_x, cur_y), ln, font=title_font, fill=fill_col)
        cur_y += line_heights[idx] + 24

    if subtitle.strip():
        cur_y += 10
        draw.text((left_x + 2, cur_y + 2), subtitle.strip(), font=sub_font, fill=(0, 0, 0, 130))
        draw.text((left_x, cur_y), subtitle.strip(), font=sub_font, fill=(226, 232, 240, 245))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(output_path, format="JPEG", quality=92, optimize=True)
    return output_path


def _wrap_cjk(text: str, draw: ImageDraw.ImageDraw, font: Any, max_width: int) -> list[str]:
    lines: list[str] = []
    for raw_para in text.splitlines():
        if not raw_para.strip():
            continue
        cur = ""
        for ch in raw_para:
            trial = cur + ch
            bb = draw.textbbox((0, 0), trial, font=font)
            if bb[2] - bb[0] <= max_width:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines


def render_info_card(
    output_path: Path,
    *,
    eyebrow: str,
    title: str,
    subtitle: str,
    sections: list[dict[str, Any]],
    footer_tip: str,
    theme: str = "ice",
) -> Path:
    """
    Render a clean, high-save Xiaohongshu 3:4 (1080x1440) editorial checklist/comparison card.
    Zero brand logos, mobile-first typography, designed to drive saves & shares.
    """
    w, h = 1080, 1440
    bg_color = (244, 248, 252) if theme == "ice" else (250, 248, 245)
    header_bg = (15, 29, 52) if theme == "ice" else (28, 35, 49)
    accent = (2, 132, 199) if theme == "ice" else (217, 119, 6)

    img = Image.new("RGB", (w, h), bg_color)
    draw = ImageDraw.Draw(img)

    # Top header banner
    draw.rectangle([0, 0, w, 300], fill=header_bg)
    draw.rectangle([0, 294, w, 300], fill=accent)

    f_eyebrow = _load_font(28, bold=True)
    f_title = _load_font(58, bold=True)
    f_sub = _load_font(30, bold=False)
    f_sec_title = _load_font(34, bold=True)
    f_item = _load_font(30, bold=False)
    f_footer = _load_font(26, bold=True)

    # Eyebrow pill
    eb_bb = draw.textbbox((0, 0), eyebrow, font=f_eyebrow)
    eb_w = eb_bb[2] - eb_bb[0]
    draw.rounded_rectangle([64, 48, 64 + eb_w + 36, 98], radius=22, fill=accent)
    draw.text((82, 57), eyebrow, font=f_eyebrow, fill=(255, 255, 255))

    draw.text((64, 120), title, font=f_title, fill=(255, 255, 255))
    draw.text((64, 206), subtitle, font=f_sub, fill=(191, 219, 254))

    # Content cards
    cur_y = 336
    card_x1, card_x2 = 56, w - 56
    inner_w = (card_x2 - card_x1) - 72

    for sec in sections:
        sec_heading = str(sec.get("heading") or "")
        bullets: list[str] = [str(x) for x in (sec.get("items") or [])]
        badge_color = tuple(sec.get("color") or accent)

        wrapped_items: list[list[str]] = [_wrap_cjk(b, draw, f_item, inner_w - 30) for b in bullets]
        body_h = 0
        for lines in wrapped_items:
            body_h += len(lines) * 42 + 12

        card_h = 74 + body_h + 24
        if cur_y + card_h > h - 125:
            card_h = max(120, h - 125 - cur_y)

        # Card shadow + white container
        draw.rounded_rectangle([card_x1 + 2, cur_y + 4, card_x2 + 2, cur_y + card_h + 4], radius=22, fill=(226, 232, 240))
        draw.rounded_rectangle([card_x1, cur_y, card_x2, cur_y + card_h], radius=22, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
        draw.rounded_rectangle([card_x1, cur_y, card_x1 + 12, cur_y + card_h], radius=6, fill=badge_color)

        draw.text((card_x1 + 36, cur_y + 22), sec_heading, font=f_sec_title, fill=(15, 23, 42))

        iy = cur_y + 76
        for lines in wrapped_items:
            if iy > cur_y + card_h - 36:
                break
            draw.ellipse([card_x1 + 38, iy + 13, card_x1 + 49, iy + 24], fill=badge_color)
            for li, ln in enumerate(lines):
                if iy > cur_y + card_h - 30:
                    break
                draw.text((card_x1 + 64, iy), ln, font=f_item, fill=(51, 65, 85))
                iy += 42
            iy += 10

        cur_y += card_h + 24

    # Footer bar
    draw.rounded_rectangle([56, h - 104, w - 56, h - 38], radius=18, fill=(224, 242, 254), outline=(125, 211, 252), width=2)
    draw.text((84, h - 86), footer_tip, font=f_footer, fill=(3, 105, 161))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="JPEG", quality=92, optimize=True)
    return output_path


def pick_resort_photo(resort_slug: str) -> tuple[Path | None, str]:
    """
    Priority picker for any resort:
    1) own_photos/<resort_slug>/ (user's own manual uploads)
    2) ai_scenes/<resort_slug>* (Nano Banana authentic iPhone scenes)
    3) stock_cc0/<resort_slug>* (Wikimedia Commons CC0/CC-BY real photos)
    """
    exts = {".jpg", ".jpeg", ".png", ".webp"}
    own_sub = OWN_DIR / resort_slug
    if own_sub.exists():
        own_files = sorted([p for p in own_sub.iterdir() if p.suffix.lower() in exts])
        if own_files:
            return own_files[0], "own_photo"
    ai_files = sorted([p for p in AI_DIR.glob(f"*{resort_slug}*") if p.suffix.lower() in exts])
    if ai_files:
        return ai_files[0], "ai_scene"
    stock_files = sorted([p for p in STOCK_DIR.glob(f"*{resort_slug}*") if p.suffix.lower() in exts])
    if stock_files:
        return stock_files[0], "stock_cc0"
    return None, ""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="北美滑雪研究所｜多风格封面与干货信息卡合成工具")
    parser.add_argument("--demo-new-year", action="store_true", help="为 2026-12-30 元旦 4 篇帖子生成实景封面与高收藏干货信息卡")
    args = parser.parse_args()

    if args.demo_new_year:
        # 1. Generate 4 Editorial Covers from Plan A AI candid scenes + 1 from Plan B CC-BY stock photo
        cover_specs = [
            (
                AI_DIR / "kirkwood_powder_20261230.jpg",
                COVERS_DIR / "editorial_kirkwood_20261230.jpg",
                "Kirkwood · 太浩湖 24h 暴降 27 寸",
                ["太浩湖一夜27寸粉雪", "元旦进山实况与避坑"],
                "1.1 转纯雪 · 1.2 放晴锁粉窗口 · 防滑链/车位/雪票指南",
                (255, 224, 92),
            ),
            (
                AI_DIR / "vail_bluebird_20261230.jpg",
                COVERS_DIR / "editorial_vail_20261230.jpg",
                "科州 & 犹他 · 12.30 真实开道排雷",
                ["元旦去科州犹他滑雪", "4大雪场开道率横评"],
                "Vail 70% / BC 60% / Park City 59% / Breck 仅 28%",
                (125, 211, 252),
            ),
            (
                AI_DIR / "whistler_alpine_20261230.jpg",
                COVERS_DIR / "editorial_whistler_20261230.jpg",
                "Whistler · 雪底 218cm 全北美最厚",
                ["惠斯勒雪底破2米！", "元旦进山老鸟叮嘱"],
                "海天高速雪胎临检 · 大风避排队树林线 · 11:15错峰午饭",
                (255, 224, 92),
            ),
            (
                AI_DIR / "parkcity_golden_20261230.jpg",
                COVERS_DIR / "editorial_parkcity_20261230.jpg",
                "北美留学生 · 元旦组局防翻车",
                ["元旦组局滑雪避雷", "这2种雪票千万别碰"],
                "闸机平板人脸核验实况 · 远离租卡黑卡 · 自助扫码取卡",
                (253, 186, 116),
            ),
        ]
        for src, dst, loc, hl, sub, col in cover_specs:
            if src.exists():
                compose_editorial_cover(src, dst, location_tag=loc, headline_lines=hl, subtitle=sub, accent_color=col)
                print(f"EDITORIAL_COVER_OK: {dst}")

        # Also create 1 Plan B Stock CC-BY cover sample (Lake Tahoe real CC-BY photo)
        tahoe_stock = STOCK_DIR / "tahoe_commons_1.jpg"
        if tahoe_stock.exists():
            compose_editorial_cover(
                tahoe_stock,
                COVERS_DIR / "stock_tahoe_editorial_sample.jpg",
                location_tag="Wikimedia CC-BY 实拍 · 太浩湖",
                headline_lines=["太浩湖元旦追粉指南", "免费商用实拍风格示范"],
                subtitle="真实摄影底图 + 极简标题叠字 · 零版权纠纷零 Logo",
                accent_color=(255, 224, 92),
            )
            print("STOCK_COVER_SAMPLE_OK: stock_tahoe_editorial_sample.jpg")

        # 2. Generate 4 High-Save Editorial Info Cards (Card 3 of each post)
        info_specs = [
            (
                CARDS_DIR / "card_tahoe_newyear_20261230.jpg",
                "2026.12.30 实采备忘录 · 收藏防走丢",
                "元旦太浩湖三大场进山攻略",
                "12.30-31 持续风雪 · 1.1 转纯雪 · 1.2 放晴锁粉窗口",
                [
                    {
                        "heading": "1. 三大雪场实况怎么选？",
                        "color": (2, 132, 199),
                        "items": [
                            "Kirkwood：24h狂降68cm(27寸)，雪底180cm，已开75道，深粉最顶但88号公路易临时清雪",
                            "Heavenly：已开95/113道(84%)，晴天看湖景爽，元旦12点前加州侧车场必须线上预约",
                            "Northstar：雪底139cm树林挡风最稳，满4人拼车直接省掉 $40 停车费",
                        ],
                    },
                    {
                        "heading": "2. 进山保命细节 & 停车时间",
                        "color": (217, 119, 6),
                        "items": [
                            "I-80 与 Hwy 50 全线防滑链管制，四驱雪胎车后备箱也必须备链防抽查",
                            "元旦顶门 7:30 前到山脚才有近处车位，晚了只能停远端坐摆渡车",
                        ],
                    },
                    {
                        "heading": "3. 没季卡怎么丝滑取票上山？",
                        "color": (5, 150, 105),
                        "items": [
                            "元旦单日窗口票 Kirkwood $216 / Heavenly $270+，提前1-3天走合作渠道省心很多",
                            "官方邮箱直发确认信到你本人邮箱 -> 到山脚自助取卡机扫二维码秒吐卡直接上缆车",
                        ],
                    },
                ],
                "提示：12.30 为元旦 1.1-1.2 实名雪票最后锁票窗口 · 不接当天急单",
                "ice",
            ),
            (
                CARDS_DIR / "card_co_ut_newyear_20261230.jpg",
                "2026.12.30 实采排雷表 · 转发给雪搭子",
                "元旦科州 & 犹他 4 大场横评",
                "数据核自 12.30 早盘官网实况 · 拒绝盲冲低开道率雪场",
                [
                    {
                        "heading": "1. 开道率与雪质实测对比",
                        "color": (2, 132, 199),
                        "items": [
                            "Vail：开 193/277 道 (70%) · 雪底 68cm · 晴冷机压雪，1.3 迎新雪（首选稳妥）",
                            "Beaver Creek：开 109/182 道 (60%) · 压雪极细、人流比 Vail 舒服太多",
                            "Park City：开 207/349 道 (59%) · 雪底 83cm · 12.31-1.2 连续三天预报雨雪补血",
                            "Breckenridge：仅开 63/226 道 (28%) · 海拔高风大，元旦不建议盲冲挤道",
                        ],
                    },
                    {
                        "heading": "2. 交通 & 停车关键提醒",
                        "color": (217, 119, 6),
                        "items": [
                            "丹佛走 I-70 隧道元旦早高峰常堵 2-3 小时，务必错峰早出发",
                            "Park City 元旦中午前车位已基本约满，直接坐免费公交或 13:00 后入场",
                        ],
                    },
                    {
                        "heading": "3. 元旦散票避坑提醒",
                        "color": (5, 150, 105),
                        "items": [
                            "1.2 元旦周六 Vail 单日窗口票已达 $355，切勿租二手季卡（闸机查脸拉黑极严）",
                            "提前 1-3 天实名出票 -> 官方邮件发二维码 -> 山脚自助取卡机扫码吐卡直上山",
                        ],
                    },
                ],
                "提示：保存图片发给同行队友对行程 · 评论区可对具体日期实况",
                "warm",
            ),
            (
                CARDS_DIR / "card_whistler_newyear_20261230.jpg",
                "2026.12.30 实采攻略 · 温哥华/西雅图必存",
                "惠斯勒 2 米雪底元旦进山卡",
                "7天狂降 136cm · 雪底 218cm 全北美最厚 · 开道 263/303 (87%)",
                [
                    {
                        "heading": "1. 海天高速 (Hwy 99) 必查项",
                        "color": (2, 132, 199),
                        "items": [
                            "Squamish 往北警察元旦抽查 M+S / 山峰雪花标雪胎，四季胎切勿硬闯",
                            "1.1 与 1.3 预报持续飘雪，早上提前 40 分钟出门防清雪车压速",
                        ],
                    },
                    {
                        "heading": "2. 老鸟躲排队 & 抗大风动线",
                        "color": (217, 119, 6),
                        "items": [
                            "早高峰避开主村长队：改走 Excalibur/Excelerator 或南边 Creekside 上山",
                            "山顶大风 Wind Hold 时别干等：先刷 Emerald / Jersey Cream 树林压雪线热身",
                            "午饭错峰 11:15 前进 Roundhouse 喝热汤，12:30 基本一座难求",
                        ],
                    },
                    {
                        "heading": "3. 元旦散票避坑与丝滑取卡",
                        "color": (5, 150, 105),
                        "items": [
                            "1.2 单日官网价已达 $349 CAD，远离盗刷黑卡与二手租卡",
                            "提前 1-3 天合作渠道实名出票 -> 官方邮件发二维码 -> 山脚自助取卡机扫码秒出卡",
                        ],
                    },
                ],
                "提示：无需排人工窗口、无需持卡人陪刷 · 丝滑刷闸机上山",
                "ice",
            ),
            (
                CARDS_DIR / "card_group_safety_20261230.jpg",
                "北美留学生组局必看 · 2026-27 避坑清单",
                "元旦组局选雪票红黑榜",
                "结合过去 48h 真实闸机查卡与黑卡锁票翻车案例整理",
                [
                    {
                        "heading": "绝对黑榜（千万别碰）",
                        "color": (220, 38, 38),
                        "items": [
                            "租二手季卡：闸机平板直接弹持卡人高清大头照，抓包当场扣卡进黑名单",
                            "收来路不明超低价黑卡票：原卡主盗刷争议撤单，到山脚直接取不出卡",
                            "买陌生人远端亲友票：要求主卡人当天先刷卡激活，人不到现场闸机过不去",
                        ],
                    },
                    {
                        "heading": "稳妥红榜（丝滑 3 步上山）",
                        "color": (5, 150, 105),
                        "items": [
                            "Step 1：提前 1-3 天走正规合作旅行社特惠雪票通道（一人一票独立实名）",
                            "Step 2：雪场官方邮箱直发含二维码 (QR Code) 的确认信到你本人邮箱",
                            "Step 3：到山脚自助取卡机扫二维码秒吐实体雪卡 -> 揣袖口直接刷缆车上山",
                        ],
                    },
                    {
                        "heading": "留学生组局省钱小技巧",
                        "color": (2, 132, 199),
                        "items": [
                            "凑满 4 人一车，Northstar / Park City / Stowe 等多场直接免 $30-$40 停车费",
                            "如有明年买季卡计划，可顺嘴问问极少量官方亲友票余位（支持消费抵扣次年季卡）",
                        ],
                    },
                ],
                "提示：今日 12.30 锁定元旦 1.1-1.3 档期最后窗口 · 收藏转给组局群",
                "warm",
            ),
        ]
        for dst, eb, ti, sub, secs, ft, th in info_specs:
            render_info_card(dst, eyebrow=eb, title=ti, subtitle=sub, sections=secs, footer_tip=ft, theme=th)
            print(f"INFO_CARD_OK: {dst}")
