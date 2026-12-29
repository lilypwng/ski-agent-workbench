from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.auto_cover import (  # noqa: E402
    RAW_DIR,
    UPLOAD_DIR,
    _resolve_resort,
    capture_ticket_price_card,
    compose_redbox_cover,
    link_cover_to_workbench,
)
from scripts.compliance_check import check_item  # noqa: E402


def _load_dotenv_vars() -> dict[str, str]:
    env_path = BASE_DIR / ".env"
    vals: dict[str, str] = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def _resolve_creds(api_base_arg: str, token_arg: str) -> tuple[str, str]:
    dotenv_vals = _load_dotenv_vars()
    api_base = (
        api_base_arg
        or os.environ.get("WORKBENCH_URL")
        or dotenv_vals.get("WORKBENCH_URL")
        or "https://ski-workbench.cloud.run"
    ).strip().rstrip("/")
    token = (
        token_arg
        or os.environ.get("WORKBENCH_INGEST_TOKEN")
        or dotenv_vals.get("WORKBENCH_INGEST_TOKEN")
        or ""
    ).strip()
    if not token:
        raise SystemExit(
            "❌ 未找到 WORKBENCH_INGEST_TOKEN。请在根目录 .env 中配置 WORKBENCH_INGEST_TOKEN=<工作台API密钥> 或传入 --token。"
        )
    return api_base, token


def cmd_fetch_briefing(args: argparse.Namespace) -> int:
    api_base, token = _resolve_creds(args.api_base, args.token)
    headers = {"X-Ingest-Token": token}
    with httpx.Client(timeout=180.0, trust_env=False) as client:
        if args.refresh_briefing:
            b_resp = client.post(
                f"{api_base}/api/ingest/daily-briefing",
                json={"force": True},
                headers=headers,
            )
            b_resp.raise_for_status()

        resp = client.get(f"{api_base}/api/intel", headers=headers)
        resp.raise_for_status()
        intel_list: list[dict[str, Any]] = resp.json()

        p_resp = client.get(f"{api_base}/api/products", headers=headers)
        products_list: list[dict[str, Any]] = p_resp.json() if p_resp.status_code == 200 else []

    latest_briefing = next(
        (x for x in intel_list if str(x.get("id", "")).startswith("briefing-")),
        None,
    )
    latest_snow = next(
        (x for x in intel_list if not str(x.get("id", "")).startswith("briefing-")),
        None,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "products": products_list,
                    "latestBriefing": latest_briefing,
                    "latestSnowIntel": latest_snow,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"🌐 工作台地址: {api_base}")
    if products_list:
        print("\n" + "=" * 72)
        print(f"📦 最新云端在售产品库（共 {len(products_list)} 项｜写帖必须严格按此最新产品与取卡流程执行）")
        print("=" * 72)
        for pr in products_list:
            status = "🟢在售" if pr.get("enabled", True) else "⏸️已暂停(禁推)"
            role = "🔥主力" if pr.get("isPrimary") else "补充"
            print(f"- [{status}·{role}] 内部代号 {pr.get('code')}: {pr.get('internal')}")
            print(f"  对外口径: {pr.get('plain')}")
    if latest_snow:
        print("\n" + "=" * 72)
        print(f"❄️ 最新官网实采雪况 | ID: {latest_snow.get('id')} | 日期: {latest_snow.get('date')} | {latest_snow.get('fetchTime')}")
        print("=" * 72)
        print(latest_snow.get("summary", ""))
        print(latest_snow.get("resortsText", ""))
    else:
        print("\n⚠️ 暂无官网实采雪况记录")

    if latest_briefing:
        print("\n" + "=" * 72)
        print(f"📊 最新每日运营与获客简报 | ID: {latest_briefing.get('id')} | 日期: {latest_briefing.get('date')} | {latest_briefing.get('fetchTime')}")
        print("=" * 72)
        print(latest_briefing.get("summary", ""))
        print(latest_briefing.get("resortsText", ""))
    else:
        print("\n⚠️ 暂无每日运营与获客简报（可加 --refresh-briefing 立即检索生成）")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    api_base, token = _resolve_creds(args.api_base, args.token)
    headers = {"X-Ingest-Token": token}

    file_path = Path(args.file)
    if not file_path.exists():
        print(f"❌ 找不到待推送文件: {file_path}")
        return 2

    raw_data = json.loads(file_path.read_text(encoding="utf-8"))
    posts: list[dict[str, Any]] = raw_data.get("posts", []) if isinstance(raw_data, dict) else raw_data
    if not isinstance(posts, list) or not posts:
        print("❌ JSON 文件中未找到 posts 数组")
        return 2

    # 1. Strict pre-flight compliance validation
    all_ok = True
    for idx, item in enumerate(posts, start=1):
        ok, errs = check_item(item, idx)
        title_preview = str(item.get("title") or "")[:38]
        if ok:
            print(f"✅ 合规通过 [{idx}/{len(posts)}] [{item.get('platform', 'xhs')}] {title_preview}")
        else:
            all_ok = False
            print(f"❌ 合规拦截 [{idx}/{len(posts)}] [{item.get('platform', 'xhs')}] {title_preview}")
            for err in errs:
                print(f"   - {err}")
    if not all_ok:
        print("🛑 存在不合规条目，已中止推送。请修正后再执行。")
        return 1

    # 2. Stamp Antigravity badge & defaults while preserving coverNote for cover generation
    today_str = args.date or datetime.now().strftime("%Y-%m-%d")
    cover_notes_by_idx: dict[int, tuple[str, str]] = {}
    batch_payload_items: list[dict[str, Any]] = []
    model_label = (args.model_name or "Gemini Carbon").strip()
    badge_text = args.badge or f"✨ 生成模型：{model_label}"
    for idx, item in enumerate(posts):
        entry = dict(item)
        entry.setdefault("date", today_str)
        entry.setdefault("pass", "Epic Pass")
        entry.setdefault("tier", "P1")
        entry.setdefault("product", "B+C")
        entry.setdefault("sourceBadge", badge_text)
        entry.setdefault("fetchTime", f"{datetime.now().strftime('%Y-%m-%d %H:%M')} · {model_label} 精撰直推")
        cover_note = str(entry.pop("coverNote", "") or "").strip()
        if entry.get("platform", "xhs") == "xhs":
            cover_notes_by_idx[idx] = (
                str(entry.get("resort") or "Vail"),
                cover_note or "旺季窗口价太狠\n千万别原价硬买！",
            )
        batch_payload_items.append(entry)

    with httpx.Client(timeout=60.0, trust_env=False) as client:
        # Optional cleanup of unclaimed Flash auto-generated posts for the target date(s)
        deleted_flash_ids: list[str] = []
        if args.replace_flash_today:
            target_dates = {str(x.get("date") or today_str) for x in batch_payload_items}
            existing = client.get(f"{api_base}/api/posts", headers=headers).json()
            for p in existing:
                badge = str(p.get("sourceBadge") or "")
                if (
                    p.get("date") in target_dates
                    and not p.get("claimedBy")
                    and ("每日实时雪况自动生成" in badge or "云端自动" in badge or "flash" in badge.lower())
                ):
                    del_r = client.delete(f"{api_base}/api/posts/{p['id']}", headers=headers)
                    if del_r.status_code < 400:
                        deleted_flash_ids.append(p["id"])
            if deleted_flash_ids:
                print(f"🧹 已清理同日未认领的 Flash 自动草稿 ({len(deleted_flash_ids)} 篇): {deleted_flash_ids}")

        # 3. Push posts batch to Cloud Run workbench
        push_resp = client.post(
            f"{api_base}/api/posts/batch",
            json={"posts": batch_payload_items},
            headers=headers,
        )
        push_resp.raise_for_status()
        push_data = push_resp.json()

    created_items: list[dict[str, Any]] = push_data.get("items") or []
    print(f"🚀 已成功推送 {len(created_items)} 篇高转化帖子至工作台 ({api_base})")

    # 4. Automatically capture official Lift Tickets price card & compose red-box cover for XHS posts
    cover_results: list[dict[str, str]] = []
    if not args.skip_covers:
        target_ticket_date = args.ticket_date or (datetime.now() + timedelta(days=4)).strftime("%Y-%m-%d")
        for idx, saved_post in enumerate(created_items):
            if saved_post.get("platform") != "xhs":
                continue
            if saved_post.get("coverImageUrl"):
                continue
            resort_raw, note_text = cover_notes_by_idx.get(
                idx, (str(saved_post.get("resort") or "Vail"), "旺季窗口价太狠\n千万别原价硬买！")
            )
            try:
                slug, resort_name, _ = _resolve_resort(resort_raw)
            except ValueError:
                slug, resort_name, _ = _resolve_resort("vail")

            post_id = saved_post["id"]
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            raw_path = RAW_DIR / f"{target_ticket_date}_{slug}_raw_{stamp}.png"
            print(f"📸 正在抓取 {resort_name} ({target_ticket_date}) 官网无 Logo 票价图并合成红框封面 -> {post_id} ...")

            cap = capture_ticket_price_card(slug, target_ticket_date, raw_path, headed=False)
            if not cap.ok or cap.raw_path is None:
                print(f"⚠️ {resort_name} 官网票价截图未成功 ({cap.reason})，可在工作台稍后补传")
                cover_results.append({"postId": post_id, "resort": resort_name, "status": "manual_needed"})
                continue

            cover_path = UPLOAD_DIR / f"cover_{slug}_{target_ticket_date}_{stamp}.png"
            compose_redbox_cover(
                raw_image_path=cap.raw_path,
                output_path=cover_path,
                note_text=note_text,
                price_boxes_norm=cap.price_boxes_norm,
                show_arrow=True,
            )
            linked = link_cover_to_workbench(
                cover_url=f"/uploads/{cover_path.name}",
                post_id=post_id,
                resort_name=resort_name,
                api_base=api_base,
                token=token,
                cover_file_path=cover_path,
            )
            cover_url = (linked or {}).get("coverImageUrl", "")
            print(f"🖼️ 封面已上传并绑定: {post_id} -> {cover_url} (识别窗口价: {cap.detected_prices})")
            cover_results.append({"postId": post_id, "resort": resort_name, "status": "attached", "coverImageUrl": cover_url})

    summary = {
        "createdCount": len(created_items),
        "ids": [x["id"] for x in created_items],
        "deletedFlashDrafts": deleted_flash_ids if args.replace_flash_today else [],
        "covers": cover_results,
    }
    print("\n📦 执行汇总:")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="北美滑雪研究所｜Antigravity 高阶模型精撰直推工具（拉取每日简报 + 合规校验 + 批量上架 + 自动生成官网红框封面）"
    )
    parser.add_argument("--api-base", default="", help="工作台地址（默认读取 .env 或 https://ski-workbench.cloud.run）")
    parser.add_argument("--token", default="", help="工作台 X-Ingest-Token（默认读取环境变量或 .env）")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser("fetch-briefing", help="从线上工作台拉取最新《每日运营与获客简报》及 11 家雪场实采雪况")
    p_fetch.add_argument("--refresh-briefing", action="store_true", help="强制先触发一次实时检索刷新今日简报")
    p_fetch.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_pub = sub.add_parser("publish", help="合规校验并将 Antigravity 生成的帖子直推至线上工作台，同时自动截屏合成红框封面")
    p_pub.add_argument("--file", required=True, help="待推送的帖子 JSON 文件路径（如 data/drafts/2026-12-28_antigravity.json）")
    p_pub.add_argument("--date", default="", help="指定帖子日期 YYYY-MM-DD（默认使用 JSON 内 date 或当天日期）")
    p_pub.add_argument("--ticket-date", default="", help="官网票价截图目标滑行日期 YYYY-MM-DD（默认 4 天后高峰/周末日期）")
    p_pub.add_argument("--model-name", default="Gemini Carbon", help="明确标注本次生成内容的模型名称（如 Gemini Carbon / Gemini Neon）")
    p_pub.add_argument("--badge", default="", help="自定义工作台卡片来源徽标（留空则自动按 --model-name 生成「✨ 生成模型：<模型名>」）")
    p_pub.add_argument("--replace-flash-today", action="store_true", help="自动清理同日未认领的 Flash 自动生成草稿")
    p_pub.add_argument("--skip-covers", action="store_true", help="跳过小红书官网红框封面自动抓取")

    args = parser.parse_args()
    if args.cmd == "fetch-briefing":
        return cmd_fetch_briefing(args)
    return cmd_publish(args)


if __name__ == "__main__":
    raise SystemExit(main())
