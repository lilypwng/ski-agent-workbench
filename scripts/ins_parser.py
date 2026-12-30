from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.ins_parser import download_ins_image_bytes, parse_public_ins_post  # noqa: E402
from scripts.antigravity_publish import _resolve_creds  # noqa: E402

INS_SAVE_DIR = BASE_DIR / "assets" / "media_library" / "ins_refs"
INS_SAVE_DIR.mkdir(parents=True, exist_ok=True)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="北美滑雪研究所｜INS 帖子分享链接无水印高清图一键提取 & 同步至工作台副图选取区"
    )
    parser.add_argument("url", help="复制的 Instagram 帖子分享链接或整段分享文案（含 instagram.com/p/...）")
    parser.add_argument("--resort", default="通用", help="关联雪场名称（如 Vail / Whistler Blackcomb / Kirkwood / Park City）")
    parser.add_argument("--post-id", default="", help="可选：直接挂载到工作台指定帖子的副图自选区（绝不覆盖原官网红框封面！）")
    parser.add_argument("--local-only", action="store_true", help="仅下载保存到本地 assets/media_library/ins_refs/，不同步云端")
    parser.add_argument("--api-base", default="", help="工作台地址（默认读取 .env）")
    parser.add_argument("--token", default="", help="工作台 X-Ingest-Token（默认读取 .env）")
    args = parser.parse_args()

    parsed = parse_public_ins_post(args.url)
    shortcode = parsed["shortcode"]
    author = parsed.get("author") or "ins"
    print(f"✅ 成功解析 INS 帖子 @{author} ({parsed['canonicalUrl']}) — 共 {parsed['imageCount']} 张无水印高清图")
    if parsed.get("caption"):
        print(f"📝 原帖文案摘要: {parsed['caption'][:140]}")

    saved_local_paths: list[Path] = []
    for item in parsed["images"]:
        idx = item["index"]
        raw_bytes, ext = download_ins_image_bytes(item["remoteUrl"])
        out_path = INS_SAVE_DIR / f"ins_{author}_{shortcode}_{idx}{ext}"
        out_path.write_bytes(raw_bytes)
        saved_local_paths.append(out_path)
        print(f"💾 已下载高清无水印图 #{idx}: {out_path} ({len(raw_bytes) // 1024} KB)")

    if args.local_only:
        return 0

    api_base, token = _resolve_creds(args.api_base, args.token)
    headers = {"X-Ingest-Token": token}
    uploaded_urls: list[str] = []

    with httpx.Client(timeout=60.0, trust_env=False) as client:
        for idx, path in enumerate(saved_local_paths, start=1):
            mime = "image/webp" if path.suffix.lower() == ".webp" else ("image/png" if path.suffix.lower() == ".png" else "image/jpeg")
            r_up = client.post(
                f"{api_base}/api/uploads",
                headers=headers,
                files={"file": (path.name, path.read_bytes(), mime)},
            )
            r_up.raise_for_status()
            up_url = r_up.json()["url"]
            uploaded_urls.append(up_url)
            # Also try registering into /api/media if the live server already supports V4.3+
            title = f"INS参考图 @{author} #{idx} ({shortcode})"
            note = f"INS链接提取参考 ({parsed['canonicalUrl']}) · 仅供副图选图参考，请确认无官方Logo"
            client.post(
                f"{api_base}/api/media",
                headers=headers,
                json={
                    "resort": args.resort,
                    "sourceType": "ins_ref",
                    "title": title,
                    "url": up_url,
                    "licenseNote": note,
                    "uploadedBy": "INS链接一键提取",
                },
            )
            print(f"☁️ 已上传至云端工作台持久存储: {api_base}{up_url}")

        if args.post_id and uploaded_urls:
            posts = client.get(f"{api_base}/api/posts", headers=headers).json()
            target = next((p for p in posts if p.get("id") == args.post_id), None)
            if not target:
                print(f"⚠️ 未找到帖子 ID={args.post_id}，图片已保存在云端和素材库。")
            else:
                # Preserve existing red-box coverImageUrl untouched! Append to galleryUrls!
                orig_cover = str(target.get("coverImageUrl") or "").strip()
                existing_gallery = [str(u).strip() for u in (target.get("galleryUrls") or []) if str(u).strip()]
                merged_gallery = list(dict.fromkeys(([orig_cover] if orig_cover else []) + existing_gallery + uploaded_urls))
                updated_post = {
                    **target,
                    "coverImageUrl": orig_cover or uploaded_urls[0],
                    "galleryUrls": merged_gallery,
                }
                r_batch = client.post(
                    f"{api_base}/api/posts/batch",
                    headers=headers,
                    json={"posts": [updated_post]},
                )
                r_batch.raise_for_status()
                print(f"📌 已无损追加至帖子 [{args.post_id}] 副图选取区（保留原红框主图 {orig_cover}，当前共 {len(merged_gallery)} 张可选图）")

    print(json.dumps({"shortcode": shortcode, "author": author, "uploadedUrls": uploaded_urls}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
