from __future__ import annotations

import argparse
import base64
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def _save_base64_image(b64_data: str, upload_dir: Path, prefix: str = "batch-cover") -> str:
    raw = b64_data.strip()
    ext = "png"
    if raw.startswith("data:") and "," in raw:
        header, raw = raw.split(",", 1)
        if "jpeg" in header or "jpg" in header:
            ext = "jpg"
        elif "webp" in header:
            ext = "webp"
    upload_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{prefix}-{uuid.uuid4().hex[:12]}.{ext}"
    (upload_dir / filename).write_bytes(base64.b64decode(raw))
    return f"/uploads/{filename}"


def _direct_db_ingest_posts(payload: Any) -> dict[str, Any]:
    from backend.compliance import inspect_text
    from backend.config import UPLOAD_DIR
    from backend.db import store

    store.init_and_seed()
    items = payload if isinstance(payload, list) else (payload.get("posts") or [])
    if not items:
        raise ValueError("posts 列表不能为空")

    today = datetime.now().strftime("%Y-%m-%d")
    created: list[dict[str, Any]] = []
    compliance_reports: list[dict[str, Any]] = []

    for raw in items:
        title = str(raw.get("title") or "").strip()
        body = str(raw.get("body") or "").strip()
        if not title or not body:
            raise ValueError("缺少 title 或 body")

        cover_url = str(raw.get("coverImageUrl") or "").strip()
        if raw.get("coverImageBase64"):
            cover_url = _save_base64_image(str(raw["coverImageBase64"]), UPLOAD_DIR)

        platform = "xianyu" if raw.get("platform") == "xianyu" else "xhs"
        resort = str(raw.get("resort") or "Epic").strip()
        category = str(raw.get("category") or "政策与票务").strip()
        post_date = str(raw.get("date") or today).strip()
        post_obj = {
            "id": raw.get("id") or f"{platform}-auto-{uuid.uuid4().hex[:10]}",
            "platform": platform,
            "date": post_date,
            "pass": raw.get("pass", "Epic Pass"),
            "tier": raw.get("tier", "P1"),
            "resort": resort,
            "category": category,
            "product": raw.get("product", "B+C"),
            "sourceBadge": raw.get("sourceBadge", "🤖 定时自动入库"),
            "filename": raw.get("filename") or f"{post_date}_{resort}_{category}_{title[:12]}",
            "fetchTime": raw.get("fetchTime") or datetime.now().strftime("%Y-%m-%d %H:%M 自动推送"),
            "validity": raw.get("validity") or ("7天" if platform == "xianyu" else "48小时"),
            "coverSuggestion": raw.get("coverSuggestion", ""),
            "coverImageUrl": cover_url,
            "title": title,
            "body": body,
            "claimedBy": "",
            "claimedAt": "",
            "metrics": raw.get("metrics") or {},
        }
        saved = store.upsert_post(post_obj)
        created.append(saved)
        chk = inspect_text(f"{title}\n{body}")
        compliance_reports.append({"id": saved["id"], "title": title, **chk})

    return {
        "delivery": "direct_db_fallback",
        "storage": store.mode,
        "createdCount": len(created),
        "ids": [x["id"] for x in created],
        "complianceSummary": compliance_reports,
    }


def _direct_db_ingest_intel(payload: dict[str, Any]) -> dict[str, Any]:
    from backend.db import store

    store.init_and_seed()
    saved = store.upsert_intel(payload)
    return {"delivery": "direct_db_fallback", "storage": store.mode, **saved}


def main() -> int:
    import os

    parser = argparse.ArgumentParser(description="推送本地 JSON 批次文案或情报摘要至工作台（支持远程 Token 与离线直写兜底）")
    parser.add_argument("--mode", choices=("posts", "intel"), required=True, help="推送目标：posts 或 intel")
    parser.add_argument("--file", required=True, help="JSON 文件路径")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000", help="工作台后端地址（如 https://xxx.run.app）")
    parser.add_argument(
        "--token",
        default=os.environ.get("WORKBENCH_INGEST_TOKEN", ""),
        help="云端工作台 X-Ingest-Token（也可通过 WORKBENCH_INGEST_TOKEN 环境变量提供）",
    )
    args = parser.parse_args()

    payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    endpoint = "/api/posts/batch" if args.mode == "posts" else "/api/intel"
    url = f"{args.api_base.rstrip('/')}{endpoint}"
    headers = {"X-Ingest-Token": args.token.strip()} if args.token.strip() else {}

    try:
        with httpx.Client(timeout=20.0, trust_env=False) as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            out = resp.json()
            if isinstance(out, dict):
                out["delivery"] = "http"
            print(json.dumps(out, ensure_ascii=False))
            return 0
    except httpx.RequestError:
        if args.mode == "posts":
            result = _direct_db_ingest_posts(payload)
        else:
            result = _direct_db_ingest_intel(payload)
        print(json.dumps(result, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
