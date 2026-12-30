from __future__ import annotations

import html
import json
import re
from typing import Any

import httpx

_IG_SHORTCODE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:instagram\.com|instagr\.am)/(?:[A-Za-z0-9._-]+/)?(p|reel|tv)/([A-Za-z0-9_-]{6,24})",
    re.IGNORECASE,
)
_IMG_INDEX_RE = re.compile(r"[?&]img_index=(\d+)", re.IGNORECASE)

_EMBED_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "iframe",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
}

_DOWNLOAD_HEADERS = {
    "User-Agent": _EMBED_HEADERS["User-Agent"],
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Referer": "https://www.instagram.com/",
}


def extract_ins_shortcode(raw_text: str) -> tuple[str, str, int | None]:
    """
    Extract (kind, shortcode, optional_1based_img_index) from any pasted Instagram share text or URL.
    Raises ValueError if no valid Instagram post/reel link is found.
    """
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("请粘贴有效的 Instagram 帖子分享链接（如 https://www.instagram.com/p/xxxxxx/）")
    match = _IG_SHORTCODE_RE.search(text)
    if not match:
        raise ValueError("未识别到有效的 Instagram 帖子链接，请确认链接中包含 instagram.com/p/ 或 /reel/")
    kind = match.group(1).lower()
    shortcode = match.group(2)
    idx_m = _IMG_INDEX_RE.search(text)
    img_index = int(idx_m.group(1)) if idx_m else None
    return kind, shortcode, img_index


def _score_ig_image_url(url: str) -> int:
    """Prefer full-resolution uncropped master URLs over cropped or downscaled srcset variants."""
    score = 100
    if "/t51.2885-19/" in url or "s150x150" in url or "s100x100" in url:
        return -1000  # Profile avatar
    # Penalize square auto-crops (c0.xxx.1080.1080a) when uncropped master exists
    if re.search(r"stp=c\d+\.", url):
        score -= 35
    # Penalize explicit downscaled sizes (p720x720, s640x640, etc.)
    sz_m = re.search(r"[ps](\d{3,4})x(\d{3,4})", url)
    if sz_m:
        w = int(sz_m.group(1))
        if w < 1080:
            score -= (1080 - w) // 10
        else:
            score += 15
    else:
        # No pXXX/sXXX resize token usually means original full-res e35 master!
        if "dst-jpg_e35" in url or "e35" in url:
            score += 50
    return score


def _asset_key_from_url(url: str) -> str:
    """Group multiple srcset resolutions of the exact same Instagram photo by its CDN filename."""
    base = url.split("?", 1)[0]
    fname = base.rsplit("/", 1)[-1]
    return fname or base


def _parse_images_from_context_json(txt: str) -> list[dict[str, Any]]:
    """Extract all carousel/single HD images if Instagram included contextJSON in the embed payload."""
    results: list[dict[str, Any]] = []
    ctx_m = re.search(r'"contextJSON"\s*:\s*"((?:\\.|[^"\\])+)"', txt)
    if not ctx_m:
        ctx_m = re.search(r'"contextJSON"\s*,\s*"((?:\\.|[^"\\])+)"', txt)
    if not ctx_m:
        return results

    try:
        unescaped_str = json.loads('"' + ctx_m.group(1) + '"')
        ctx_obj = json.loads(unescaped_str)
    except Exception:
        return results

    gql = ctx_obj.get("gql_data") if isinstance(ctx_obj, dict) else None
    if not isinstance(gql, dict):
        return results
    media = gql.get("shortcode_media") or gql.get("xdt_shortcode_media")
    if not isinstance(media, dict):
        return results

    sidecar_edges = (
        media.get("edge_sidecar_to_children", {}).get("edges")
        if isinstance(media.get("edge_sidecar_to_children"), dict)
        else None
    )
    nodes = (
        [e.get("node") for e in sidecar_edges if isinstance(e, dict) and isinstance(e.get("node"), dict)]
        if sidecar_edges
        else [media]
    )

    for idx, node in enumerate(nodes, start=1):
        best_url = ""
        resources = node.get("display_resources")
        if isinstance(resources, list) and resources:
            best_res = max(
                (r for r in resources if isinstance(r, dict) and r.get("src")),
                key=lambda r: int(r.get("config_width") or 0),
                default=None,
            )
            if best_res:
                best_url = str(best_res["src"])
        if not best_url and node.get("display_url"):
            best_url = str(node["display_url"])
        if best_url:
            results.append(
                {
                    "index": idx,
                    "remoteUrl": html.unescape(best_url.replace("\\/", "/")),
                    "isVideoCover": bool(node.get("is_video")),
                    "width": int(node.get("dimensions", {}).get("width") or 1080)
                    if isinstance(node.get("dimensions"), dict)
                    else 1080,
                    "height": int(node.get("dimensions", {}).get("height") or 1350)
                    if isinstance(node.get("dimensions"), dict)
                    else 1350,
                }
            )
    return results


def _parse_images_from_embed_dom(txt: str) -> list[dict[str, Any]]:
    """Extract watermark-free HD master URLs from SSR EmbeddedMediaImage tags and srcset candidates."""
    best_by_key: dict[str, tuple[int, str]] = {}
    ordered_keys: list[str] = []

    def _consider(raw_u: str) -> None:
        clean_u = html.unescape(raw_u.replace("\\/", "/").replace("\\u0026", "&")).strip()
        if not clean_u.startswith("http"):
            return
        sc = _score_ig_image_url(clean_u)
        if sc < 0:
            return
        key = _asset_key_from_url(clean_u)
        if key not in best_by_key:
            ordered_keys.append(key)
            best_by_key[key] = (sc, clean_u)
        elif sc > best_by_key[key][0]:
            best_by_key[key] = (sc, clean_u)

    for tag_m in re.finditer(r'<img[^>]*class="[^"]*EmbeddedMediaImage[^"]*"[^>]*>', txt):
        tag = tag_m.group(0)
        src_m = re.search(r'\bsrc="([^"]+)"', tag)
        if src_m:
            _consider(src_m.group(1))
        srcset_m = re.search(r'\bsrcset="([^"]+)"', tag)
        if srcset_m:
            for part in html.unescape(srcset_m.group(1)).split(","):
                u_part = part.strip().split(" ")[0].strip()
                if u_part:
                    _consider(u_part)

    # Also check any display_url fields present in inline JSON blocks
    for disp_m in re.finditer(r'"display_url"\s*:\s*"([^"]+)"', txt):
        _consider(disp_m.group(1))

    return [
        {
            "index": idx,
            "remoteUrl": best_by_key[k][1],
            "isVideoCover": False,
        }
        for idx, k in enumerate(ordered_keys, start=1)
    ]


def parse_public_ins_post(raw_url_or_text: str, timeout: float = 20.0) -> dict[str, Any]:
    """
    Parse a public Instagram post share link via Instagram's official public embed endpoint
    without bypassing any login gate, anti-bot challenge, or CAPTCHA.
    Returns metadata + watermark-free HD remote image URLs.
    """
    kind, shortcode, img_index = extract_ins_shortcode(raw_url_or_text)
    canonical_url = f"https://www.instagram.com/{kind}/{shortcode}/"
    embed_url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"

    with httpx.Client(timeout=timeout, follow_redirects=True, headers=_EMBED_HEADERS) as client:
        resp = client.get(embed_url)
        if resp.status_code == 404:
            raise ValueError("该 Instagram 帖子不存在或已被原作者删除（HTTP 404）。")
        if resp.status_code == 429:
            raise ValueError(
                "Instagram 当前对该服务器 IP 触发了临时访问频控（HTTP 429）。"
                "你可在本地终端运行 python scripts/ins_parser.py 解析同步，或直接截图/保存后上传到本帖副图区。"
            )
        if resp.status_code >= 400:
            raise ValueError(f"无法访问该 Instagram 公开帖子（HTTP {resp.status_code}）。")

        txt = resp.text

    # Extract author & caption if available
    author = ""
    author_m = re.search(r'alt="Instagram post shared by (?:&#064;|@)([^"]+)"', txt) or re.search(
        r'class="UsernameText"[^>]*>([^<]+)<', txt
    )
    if author_m:
        author = html.unescape(author_m.group(1)).strip()

    caption = ""
    cap_m = re.search(r'<div class="Caption"[^>]*>([\s\S]*?)</div>', txt)
    if cap_m:
        raw_cap = re.sub(r"<[^>]+>", " ", html.unescape(cap_m.group(1)))
        raw_cap = re.sub(r"\bView all(?:\s+\d+)?\s+comments\b", "", raw_cap, flags=re.IGNORECASE)
        caption = " ".join(raw_cap.split()).strip()
        if author and caption.lower().startswith(author.lower() + " "):
            caption = caption[len(author) :].strip()

    items = _parse_images_from_context_json(txt)
    if not items:
        items = _parse_images_from_embed_dom(txt)

    if not items:
        if "EmbedBrokenMedia" in txt or "Sorry, this page isn't available" in txt:
            raise ValueError("该 Instagram 帖子已失效、已删除或为非公开私密账号内容，无法公开提取。")
        raise ValueError(
            "未能从该公开嵌入页提取到无水印原图（可能是纯视频无封面、私密贴或云端 IP 被限流）；"
            "可在本地运行 python scripts/ins_parser.py 或直接上传图片到副图区。"
        )

    # If user pasted a link with ?img_index=N on a carousel, keep all images but note preferred index
    return {
        "shortcode": shortcode,
        "kind": kind,
        "canonicalUrl": canonical_url,
        "author": author,
        "caption": caption[:500],
        "preferredIndex": img_index,
        "imageCount": len(items),
        "images": items,
    }


def download_ins_image_bytes(remote_url: str, timeout: float = 20.0) -> tuple[bytes, str]:
    """Download the extracted watermark-free HD image bytes from Instagram CDN."""
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=_DOWNLOAD_HEADERS) as client:
        r = client.get(remote_url)
        r.raise_for_status()
        ct = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()
        ext = ".webp" if "webp" in ct else (".png" if "png" in ct else ".jpg")
        return r.content, ext
