from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.compliance import inspect_text  # noqa: E402


def check_item(item: dict[str, Any], idx: int) -> tuple[bool, list[str]]:
    platform = str(item.get("platform") or "xhs").strip()
    title = str(item.get("title") or "").strip()
    body = str(item.get("body") or "").strip()
    combined = f"{title}\n{body}"
    res = inspect_text(combined, title=title, platform=platform)
    errors: list[str] = []
    if res.get("titleTooLong"):
        errors.append(f"小红书标题超长 ({len(title)}/20字): 请严格压缩至 20 字以内")
    if res["leaks"]:
        errors.append(f"内部代号泄密: {', '.join(res['leaks'])}")
    if res["risks"]:
        errors.append(f"平台风控词: {', '.join(res['risks'])}")
    if res["adBanned"]:
        errors.append(f"违禁词/土味词: {', '.join(res['adBanned'])}")
    if not res["hasDisclaimer"]:
        errors.append("缺少必带免责声明「具体以实时报价和余位为准」")
    if any(k in combined for k in ("房态", "酒店", "酒票", "打包套餐", "单订酒店", "提前7天", "提前 7 天")):
        errors.append("当前仅做纯雪票业务，正文/标题请移除「房态」及已下线的酒店或酒票套餐描述")
    return (len(errors) == 0, errors)


def main() -> int:
    parser = argparse.ArgumentParser(description="北美滑雪研究所｜自动化合规自检脚本")
    parser.add_argument("input_file", help="待检测的 JSON 批次文件（含 posts 数组或直接数组）")
    args = parser.parse_args()

    path = Path(args.input_file)
    if not path.exists():
        print(f"❌ 找不到文件: {path}")
        return 2

    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("posts", []) if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        print("❌ JSON 中未找到待校验的 posts 列表")
        return 2

    all_ok = True
    for idx, item in enumerate(items, start=1):
        ok, errs = check_item(item, idx)
        title_preview = str(item.get("title") or "")[:36]
        if ok:
            print(f"✅ [{idx}/{len(items)}] PASS | {item.get('platform', 'xhs')} | {title_preview}")
        else:
            all_ok = False
            print(f"❌ [{idx}/{len(items)}] FAIL | {item.get('platform', 'xhs')} | {title_preview}")
            for e in errs:
                print(f"   - {e}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
