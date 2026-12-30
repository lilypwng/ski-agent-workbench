from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.auto_cover import (
    RAW_DIR,
    UPLOAD_DIR,
    _resolve_resort,
    capture_ticket_price_card,
    compose_redbox_cover,
    link_cover_to_workbench,
)
from scripts.scrape_ski_intel import push_intel_to_workbench, scrape_all

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("daily_auto_pipeline")


def _configure_stdio_utf8() -> None:
    """Prevent Windows GBK codepage errors when logging Chinese text or emojis in background sidecars."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_dotenv_vars() -> dict[str, str]:
    """Load KEY=VALUE pairs from workspace .env so background sidecar runs work without shell env setup."""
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


def _auto_attach_redbox_covers(
    cover_tasks: list[dict[str, str]],
    api_base: str,
    token: str,
) -> list[dict[str, str]]:
    """
    For each newly generated Xiaohongshu post, automatically capture the resort's official
    Lift Tickets price card via Playwright, render the in-screenshot red box + arrow + note,
    upload to the cloud workbench, and attach coverImageUrl to the post.
    """
    results: list[dict[str, str]] = []
    # Pick an upcoming peak/weekend target date (3 days out) so real dynamic window price shows clearly
    target_ticket_date = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")

    for task in cover_tasks:
        post_id = task.get("postId", "")
        resort_raw = task.get("resort", "vail")
        note_text = task.get("coverNote") or "旺季窗口价太狠\n千万别硬买！"

        try:
            slug, resort_name, _ = _resolve_resort(resort_raw)
        except ValueError:
            slug, resort_name, _ = _resolve_resort("vail")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        raw_path = RAW_DIR / f"{target_ticket_date}_{slug}_raw_{stamp}.png"
        logger.info("自动截取官网票价并合成红框封面: post=%s resort=%s date=%s", post_id, resort_name, target_ticket_date)

        cap = capture_ticket_price_card(slug, target_ticket_date, raw_path, headed=False)
        if not cap.ok or cap.raw_path is None:
            logger.warning("官网票价截图触发反爬或未加载 (%s)，保留待手动补图状态", cap.reason)
            results.append({"postId": post_id, "resort": resort_name, "status": "manual_needed", "reason": cap.reason})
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
        results.append(
            {
                "postId": post_id,
                "resort": resort_name,
                "status": "attached" if linked else "uploaded_unlinked",
                "coverImageUrl": (linked or {}).get("coverImageUrl", ""),
            }
        )
    return results


def main() -> int:
    _configure_stdio_utf8()
    dotenv_vals = _load_dotenv_vars()

    parser = argparse.ArgumentParser(
        description="北美滑雪研究所｜每日全自动 4 步流水线：抓实时雪况 -> 生成运营与获客简报 -> 生成合规帖子 -> 官网自动截屏合成红框封面"
    )
    parser.add_argument(
        "--api-base",
        default=os.environ.get("WORKBENCH_URL") or dotenv_vals.get("WORKBENCH_URL") or "https://ski-workbench.cloud.run",
        help="线上工作台地址（例如 https://ski-workbench.cloud.run）",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("WORKBENCH_INGEST_TOKEN") or dotenv_vals.get("WORKBENCH_INGEST_TOKEN") or "",
        help="云端工作台 X-Ingest-Token（来自「⚙️ API配置」或本地 .env）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="即使今日已生成过简报/帖子也强制重新生成",
    )
    parser.add_argument("--xhs-count", type=int, default=2, help="每日生成小红书帖子数量（1-4）")
    parser.add_argument("--xianyu-count", type=int, default=1, help="每日生成闲鱼文案数量（0-2）")
    parser.add_argument("--skip-covers", action="store_true", help="跳过官网票价自动截屏红框合成")
    parser.add_argument(
        "--briefing-only",
        action="store_true",
        help="仅抓取实时雪况并生成《每日运营与获客简报》，不在云端用 Flash 模型自动生稿（留给 Antigravity 高阶模型精撰直推）",
    )
    args = parser.parse_args()

    api_base = args.api_base.strip().rstrip("/")
    token = args.token.strip()
    if not token:
        logger.error("缺少 WORKBENCH_INGEST_TOKEN。请在 GitHub Secrets 中配置 WORKBENCH_INGEST_TOKEN。")
        return 1

    headers = {"X-Ingest-Token": token}

    # 1. Scrape real-time P1 + P2 snow & terrain conditions
    logger.info("步骤 1/4：开始实时抓取北美 P1/P2 雪场官网雪况与开放率...")
    payload = scrape_all(tiers=("P1", "P2"))
    logger.info("抓取完成：共 %d 家雪场（%s）", len(payload["resorts"]), payload["fetchTime"])

    # 2. Push today's real-time snow intel to cloud workbench
    logger.info("步骤 2/4：推送当日实时雪况至云端工作台 (%s)...", api_base)
    intel_item = push_intel_to_workbench(payload, api_base=api_base, token=token)

    with httpx.Client(timeout=180.0, trust_env=False) as client:
        # 3. Search past-24h web dynamics & generate Daily Operations & Acquisition Briefing (with retry on transient 502/503/429)
        logger.info("步骤 3/4：检索过去 24 小时雪场与小红书动态，生成《每日运营与获客简报》...")
        brief_resp: httpx.Response | None = None
        for attempt in range(1, 4):
            brief_resp = client.post(
                f"{api_base}/api/ingest/daily-briefing",
                json={"date": payload["date"], "force": args.force},
                headers=headers,
            )
            if brief_resp.status_code < 400:
                break
            if "API key" in brief_resp.text:
                logger.warning(
                    "实时雪况已入库，但工作台尚未配置有效的 Gemini API Key (%s)，请先在「⚙️ API配置」填入有效的 AIza... 密钥。",
                    brief_resp.text[:200],
                )
                return 1
            if brief_resp.status_code in {429, 502, 503, 504} and attempt < 3:
                wait_sec = 15 * attempt
                logger.warning(
                    "运营简报生成遇到上游临时繁忙 (HTTP %d)，%d 秒后进行第 %d/3 次重试...",
                    brief_resp.status_code,
                    wait_sec,
                    attempt + 1,
                )
                time.sleep(wait_sec)
                continue
            break

        assert brief_resp is not None
        if brief_resp.status_code >= 400:
            logger.warning("生成运营简报返回 %d: %s", brief_resp.status_code, brief_resp.text[:240])
            brief_data: dict[str, object] = {"error": brief_resp.text[:240]}
        else:
            logger.info("《每日运营与获客简报》已入库！")
            brief_data = brief_resp.json()
            brief_obj = brief_data.get("briefing") if isinstance(brief_data, dict) else None
            if isinstance(brief_obj, dict) and brief_obj.get("resortsText"):
                out_dir = BASE_DIR / "data" / "intel" / str(payload["date"])
                out_dir.mkdir(parents=True, exist_ok=True)
                md_path = out_dir / "daily_briefing.md"
                md_body = (
                    f"# {brief_obj.get('summary', '每日纯雪票运营与获客简报')}\n\n"
                    f"- 采集时间：{brief_obj.get('fetchTime', '')}\n"
                    f"- 云端同步：{api_base}\n\n"
                    f"{brief_obj.get('resortsText', '')}\n"
                )
                md_path.write_text(md_body, encoding="utf-8")
                logger.info("简报已同步归档至本地：%s", md_path)

        if args.briefing_only:
            briefing_id = (brief_data.get("briefing") or {}).get("id") if isinstance(brief_data, dict) else None
            out = {
                "mode": "briefing_only",
                "date": payload["date"],
                "intelId": intel_item["id"],
                "briefingId": briefing_id,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            if not briefing_id:
                logger.error("实时雪况已入库，但《每日运营与获客简报》连续 3 次重试后仍未生成。")
                return 1
            logger.info("已按 --briefing-only 完成每日雪况与获客简报更新（帖子将由 Antigravity 模型精撰直推）。")
            return 0

        # 4. Generate compliant Xiaohongshu + Xianyu posts grounded in snow intel + briefing
        logger.info("步骤 4/4：基于实时雪况 + 运营获客简报自动生成合规小红书 & 闲鱼帖子并上架...")
        body = {
            "intelId": intel_item["id"],
            "force": args.force,
            "xhsCount": args.xhs_count,
            "xianyuCount": args.xianyu_count,
        }
        resp = client.post(f"{api_base}/api/ingest/auto-generate", json=body, headers=headers)
        if resp.status_code >= 400:
            logger.error("自动生成帖子接口返回 %d: %s", resp.status_code, resp.text)
        resp.raise_for_status()
        gen_result = resp.json()

    cover_results: list[dict[str, str]] = []
    cover_tasks = gen_result.get("coverTasks") or []
    if not args.skip_covers and cover_tasks:
        logger.info("附加步骤：为 %d 篇新生成小红书帖子自动截取官网票价并合成红框封面...", len(cover_tasks))
        cover_results = _auto_attach_redbox_covers(cover_tasks, api_base=api_base, token=token)

    summary_out = {**gen_result, "autoCovers": cover_results}
    logger.info(
        "每日全自动流水线执行完成！情报 ID=%s，新增帖子=%s，自动红框封面=%d",
        intel_item["id"],
        gen_result.get("createdCount"),
        sum(1 for c in cover_results if c.get("status") == "attached"),
    )
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
