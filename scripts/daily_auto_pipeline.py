from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.scrape_ski_intel import push_intel_to_workbench, scrape_all

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("daily_auto_pipeline")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="北美滑雪研究所｜每日全自动流水线：抓实时雪况 -> 推云端情报池 -> AI 自动生成合规帖子并上架"
    )
    parser.add_argument(
        "--api-base",
        default=os.environ.get("WORKBENCH_URL", "https://ski-workbench.cloud.run"),
        help="线上工作台地址（例如 https://ski-workbench.cloud.run）",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("WORKBENCH_INGEST_TOKEN", ""),
        help="云端工作台 X-Ingest-Token（来自「⚙️ API配置」）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="即使今日已生成过自动帖子也强制重新生成",
    )
    parser.add_argument("--xhs-count", type=int, default=2, help="每日生成小红书帖子数量（1-3）")
    parser.add_argument("--xianyu-count", type=int, default=1, help="每日生成闲鱼文案数量（0-2）")
    args = parser.parse_args()

    api_base = args.api_base.strip().rstrip("/")
    token = args.token.strip()
    if not token:
        logger.error("缺少 WORKBENCH_INGEST_TOKEN。请在 GitHub Secrets 中配置 WORKBENCH_INGEST_TOKEN（从工作台「⚙️ API配置」复制）。")
        return 1

    # 1. Scrape real-time P1 + P2 snow & terrain conditions
    logger.info("步骤 1/3：开始实时抓取北美 P1/P2 雪场官网雪况与开放率...")
    payload = scrape_all(tiers=("P1", "P2"))
    logger.info("抓取完成：共 %d 家雪场（%s）", len(payload["resorts"]), payload["fetchTime"])

    # 2. Push today's real-time intel to cloud workbench
    logger.info("步骤 2/3：推送当日实时情报至云端工作台 (%s)...", api_base)
    intel_item = push_intel_to_workbench(payload, api_base=api_base, token=token)

    # 3. Trigger server-side AI generation + compliance check + publish
    logger.info("步骤 3/3：基于当日实时情报自动生成合规小红书 & 闲鱼帖子并上架...")
    headers = {"X-Ingest-Token": token}
    body = {
        "intelId": intel_item["id"],
        "force": args.force,
        "xhsCount": args.xhs_count,
        "xianyuCount": args.xianyu_count,
    }
    with httpx.Client(timeout=180.0, trust_env=False) as client:
        resp = client.post(f"{api_base}/api/ingest/auto-generate", json=body, headers=headers)
        if resp.status_code == 400 and "Gemini API Key" in resp.text:
            logger.warning(
                "实时雪况情报已成功更新到工作台！但尚未在「⚙️ API配置」中配置 Gemini API Key，本次跳过自动生稿。配置密钥后下次定时任务将自动生成帖子。"
            )
            print(json.dumps({"intelUpdated": True, "postsGenerated": 0, "notice": "missing_gemini_api_key"}, ensure_ascii=False))
            return 0
        if resp.status_code >= 400:
            logger.error("自动生成帖子接口返回 %d: %s", resp.status_code, resp.text)
        resp.raise_for_status()
        gen_result = resp.json()

    logger.info(
        "每日全自动流水线执行完成！情报 ID=%s，新增帖子=%s，使用模型=%s",
        intel_item["id"],
        gen_result.get("createdCount"),
        gen_result.get("modelUsed", "-"),
    )
    print(json.dumps(gen_result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
