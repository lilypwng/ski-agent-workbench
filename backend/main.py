from __future__ import annotations

import asyncio
import base64
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .ai_service import build_effective_system_prompt, call_gemini_with_fallback
from .compliance import inspect_text
from .config import ASSETS_DIR, UPLOAD_DIR, WEB_DIR
from .db import store
from .events import broker
from .seed_data import SEED_PRODUCTS

app = FastAPI(
    title="北美滑雪研究所｜多人在线工作台 API",
    version="4.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")


@app.on_event("startup")
def on_startup() -> None:
    store.init_and_seed()


def _save_base64_image(b64_data: str, prefix: str = "cover") -> str:
    """Persist a base64 or data-URL image to data/uploads and return its /uploads/... URL."""
    raw = b64_data.strip()
    ext = "png"
    if raw.startswith("data:") and "," in raw:
        header, raw = raw.split(",", 1)
        if "jpeg" in header or "jpg" in header:
            ext = "jpg"
        elif "webp" in header:
            ext = "webp"
    binary = base64.b64decode(raw)
    filename = f"{prefix}-{uuid.uuid4().hex[:12]}.{ext}"
    (UPLOAD_DIR / filename).write_bytes(binary)
    return f"/uploads/{filename}"


@app.get("/")
def serve_index() -> FileResponse:
    index_path = WEB_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="web/index.html not found")
    return FileResponse(
        str(index_path),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/health")
def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "storage": store.mode,
        "onlineCount": broker.online_count,
        "version": "4.0",
    }


@app.get("/api/bootstrap")
def bootstrap_data() -> dict[str, Any]:
    return {
        "posts": store.list_posts(),
        "intel": store.list_intel(),
        "virals": store.list_virals(),
        "scripts": store.list_scripts(),
        "sopModules": store.list_sop(),
        "anchors": store.list_anchors(),
        "products": SEED_PRODUCTS,
        "config": store.get_config(),
        "onlineCount": broker.online_count,
    }


@app.get("/api/events")
async def sse_events(request: Request) -> StreamingResponse:
    queue = broker.subscribe()

    async def event_stream():
        try:
            hello = {
                "type": "connected",
                "onlineCount": broker.online_count,
                "storage": store.mode,
            }
            yield f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            broker.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ==================== POSTS (XHS & XIANYU) ====================

@app.get("/api/posts")
def list_posts(platform: str | None = None) -> list[dict[str, Any]]:
    items = store.list_posts()
    if platform:
        items = [p for p in items if p.get("platform") == platform]
    return items


@app.post("/api/posts")
async def create_or_save_post(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not payload.get("title") or not payload.get("body"):
        raise HTTPException(status_code=400, detail="title 与 body 不能为空")
    saved = store.upsert_post(payload)
    await broker.broadcast("posts", "upsert", saved["id"])
    return saved


@app.put("/api/posts/{post_id}")
async def update_post(post_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    payload["id"] = post_id
    saved = store.upsert_post(payload)
    await broker.broadcast("posts", "upsert", post_id)
    return saved


@app.delete("/api/posts/{post_id}")
async def delete_post(post_id: str) -> dict[str, Any]:
    ok = store.delete_post(post_id)
    if not ok:
        raise HTTPException(status_code=404, detail="帖子不存在或已被删除")
    await broker.broadcast("posts", "delete", post_id)
    return {"deleted": True, "id": post_id}


@app.post("/api/posts/{post_id}/claim")
async def claim_post(post_id: str, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    agent_name = str(payload.get("agentName") or "").strip()
    if not agent_name:
        raise HTTPException(status_code=400, detail="请先设置当前代理昵称")
    status, post = store.claim_post(post_id, agent_name)
    if status == "not_found":
        raise HTTPException(status_code=404, detail="该内容已被删除或不存在")
    if status == "conflict" and post is not None:
        return JSONResponse(
            status_code=409,
            content={
                "detail": f"手慢一步！该内容已被「{post.get('claimedBy')}」于 {post.get('claimedAt')} 取走锁定。",
                "post": post,
            },
        )
    await broker.broadcast("posts", "claim", post_id)
    return JSONResponse(status_code=200, content=post)


@app.post("/api/posts/{post_id}/release")
async def release_post(post_id: str) -> dict[str, Any]:
    post = store.release_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="该内容不存在")
    await broker.broadcast("posts", "release", post_id)
    return post


@app.post("/api/posts/batch")
async def batch_ingest_posts(payload: Any = Body(...)) -> dict[str, Any]:
    """
    Standard local & automation ingestion endpoint.
    Accepts either {"posts": [...], "strictCompliance": false} or a raw JSON list [...].
    Supports optional coverImageBase64 to automatically save cover PNG/JPG to /uploads/.
    """
    strict = False
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("posts") or []
        strict = bool(payload.get("strictCompliance", False))
    else:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象或数组")

    if not items:
        raise HTTPException(status_code=400, detail="posts 列表不能为空")

    today = datetime.now().strftime("%Y-%m-%d")
    created: list[dict[str, Any]] = []
    compliance_reports: list[dict[str, Any]] = []

    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail=f"第 {idx + 1} 条数据格式无效")
        title = str(raw.get("title") or "").strip()
        body = str(raw.get("body") or "").strip()
        if not title or not body:
            raise HTTPException(status_code=400, detail=f"第 {idx + 1} 条缺少 title 或 body")

        chk = inspect_text(f"{title}\n{body}")
        if strict and not chk["ok"]:
            raise HTTPException(
                status_code=422,
                detail=f"第 {idx + 1} 条「{title[:20]}」合规校验未通过: {chk}",
            )

        cover_url = str(raw.get("coverImageUrl") or "").strip()
        if raw.get("coverImageBase64"):
            cover_url = _save_base64_image(str(raw["coverImageBase64"]), prefix="batch-cover")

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
            "product": raw.get("product", "C"),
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
        compliance_reports.append({"id": saved["id"], "title": title, **chk})

    await broker.broadcast("posts", "batch_upsert", ",".join(x["id"] for x in created))
    return {
        "createdCount": len(created),
        "ids": [x["id"] for x in created],
        "items": created,
        "complianceSummary": compliance_reports,
    }


# ==================== INTEL ====================

@app.get("/api/intel")
def list_intel() -> list[dict[str, Any]]:
    return store.list_intel()


@app.post("/api/intel")
async def create_intel(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    saved = store.upsert_intel(payload)
    await broker.broadcast("intel", "upsert", saved["id"])
    return saved


@app.delete("/api/intel/{intel_id}")
async def delete_intel(intel_id: str) -> dict[str, Any]:
    ok = store.delete_intel(intel_id)
    if not ok:
        raise HTTPException(status_code=404, detail="情报记录不存在")
    await broker.broadcast("intel", "delete", intel_id)
    return {"deleted": True, "id": intel_id}


# ==================== VIRALS ====================

@app.get("/api/virals")
def list_virals() -> list[dict[str, Any]]:
    return store.list_virals()


@app.post("/api/virals")
async def create_viral(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    saved = store.upsert_viral(payload)
    await broker.broadcast("virals", "upsert", saved["id"])
    return saved


@app.delete("/api/virals/{viral_id}")
async def delete_viral(viral_id: str) -> dict[str, Any]:
    ok = store.delete_viral(viral_id)
    if not ok:
        raise HTTPException(status_code=404, detail="复盘记录不存在")
    await broker.broadcast("virals", "delete", viral_id)
    return {"deleted": True, "id": viral_id}


# ==================== SCRIPTS ====================

@app.get("/api/scripts")
def list_scripts() -> list[dict[str, Any]]:
    return store.list_scripts()


@app.post("/api/scripts")
async def create_script(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not payload.get("title") or not payload.get("content"):
        raise HTTPException(status_code=400, detail="title 与 content 不能为空")
    saved = store.upsert_script(payload)
    await broker.broadcast("scripts", "upsert", saved["id"])
    return saved


@app.put("/api/scripts/{script_id}")
async def update_script(script_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    payload["id"] = script_id
    saved = store.upsert_script(payload)
    await broker.broadcast("scripts", "upsert", script_id)
    return saved


@app.patch("/api/scripts/{script_id}/star")
async def toggle_script_star(
    script_id: str, payload: dict[str, Any] | None = Body(default=None)
) -> dict[str, Any]:
    in_sop = payload.get("inSop") if isinstance(payload, dict) and "inSop" in payload else None
    updated = store.toggle_script_star(script_id, in_sop=in_sop)
    if not updated:
        raise HTTPException(status_code=404, detail="话术不存在")
    await broker.broadcast("scripts", "star", script_id)
    return updated


@app.delete("/api/scripts/{script_id}")
async def delete_script(script_id: str) -> dict[str, Any]:
    ok = store.delete_script(script_id)
    if not ok:
        raise HTTPException(status_code=404, detail="话术不存在")
    await broker.broadcast("scripts", "delete", script_id)
    return {"deleted": True, "id": script_id}


# ==================== SOP ====================

@app.get("/api/sop")
def list_sop() -> list[dict[str, Any]]:
    return store.list_sop()


@app.put("/api/sop/{sop_id}")
async def update_sop(sop_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    updated = store.update_sop(sop_id, payload.get("title"), str(payload.get("content") or ""))
    if not updated:
        raise HTTPException(status_code=404, detail="SOP 模块不存在")
    await broker.broadcast("sop", "upsert", sop_id)
    return updated


@app.get("/api/sop/export")
def export_sop_markdown() -> Response:
    today = datetime.now().strftime("%Y-%m-%d")
    modules = store.list_sop()
    starred = [s for s in store.list_scripts() if s.get("inSop")]
    lines = [f"# 北美滑雪研究所｜代理商培训 SOP 手册\n\n> 导出日期：{today}\n\n---\n"]
    for m in modules:
        lines.append(f"## {m['title']}\n\n{m['content']}\n\n---\n")
    lines.append("## 模块 5：精选必背销售话术\n")
    for idx, s in enumerate(starred, start=1):
        lines.append(f"### {idx}. 【{s['category']}】{s['title']}\n\n{s['content']}\n")
    md = "\n".join(lines)
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="ski_agent_sop_{today}.md"'
        },
    )


# ==================== ANCHORS & CONFIG ====================

@app.get("/api/anchors")
def list_anchors() -> list[dict[str, Any]]:
    return store.list_anchors()


@app.post("/api/anchors")
async def create_anchor(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    saved = store.upsert_anchor(payload)
    await broker.broadcast("anchors", "upsert", saved["id"])
    return saved


@app.put("/api/anchors/{anchor_id}")
async def update_anchor(anchor_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    payload["id"] = anchor_id
    saved = store.upsert_anchor(payload)
    await broker.broadcast("anchors", "upsert", anchor_id)
    return saved


@app.delete("/api/anchors/{anchor_id}")
async def delete_anchor(anchor_id: str) -> dict[str, Any]:
    ok = store.delete_anchor(anchor_id)
    if not ok:
        raise HTTPException(status_code=404, detail="范文锚点不存在")
    await broker.broadcast("anchors", "delete", anchor_id)
    return {"deleted": True, "id": anchor_id}


@app.get("/api/config")
def get_config() -> dict[str, Any]:
    return store.get_config()


@app.put("/api/config")
async def update_config(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    updated = store.update_config(
        system_prompt=payload.get("systemPrompt"),
        model_chain=payload.get("modelChain"),
        gemini_api_key=payload.get("geminiApiKey"),
    )
    await broker.broadcast("config", "update", "prompt_kernel")
    return updated


# ==================== UPLOADS & COMPLIANCE ====================

@app.post("/api/uploads")
async def upload_image(file: UploadFile = File(...)) -> dict[str, str]:
    suffix = Path(file.filename or "upload.png").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        suffix = ".png"
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片大小不能超过 10MB")
    filename = f"img-{uuid.uuid4().hex[:12]}{suffix}"
    (UPLOAD_DIR / filename).write_bytes(content)
    return {"url": f"/uploads/{filename}", "filename": filename}


@app.post("/api/compliance/check")
def check_compliance(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return inspect_text(str(payload.get("text") or ""))


# ==================== AI PROXY ENDPOINTS ====================

@app.post("/api/ai/direct-parse")
async def ai_direct_parse(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    raw = str(payload.get("rawText") or "").strip()
    target = str(payload.get("target") or "auto")
    def_resort = str(payload.get("defaultResort") or "自动识别")
    def_prod = str(payload.get("defaultProduct") or "C")
    if not raw:
        raise HTTPException(status_code=400, detail="请先粘贴成稿内容")

    cfg = store.get_config()
    api_key = store.get_gemini_api_key()
    sys_prompt = (
        "你是严格的无损结构化提取器。任务：将用户粘贴的成稿拆分为 JSON 数组。\n"
        "【绝对红线】：严禁改写、润色、删减或替换用户原文标题与正文中的任何一个字！必须 100% 原样保留（Verbatim）！"
        "只负责把标题、正文、主图建议拆到对应字段，并自动推断 platform ('xhs' 或 'xianyu')、resort、category。"
    )
    user_prompt = (
        f"目标分区偏好：{target}，默认雪场：{def_resort}，默认产品标签：{def_prod}。\n"
        '请返回 JSON 数组：[{"platform":"xhs"|"xianyu","resort":"雪场名","category":"政策与票务"|"酒店与套餐"|"每日雪况"|"攻略种草",'
        f'"product":"{def_prod}","coverSuggestion":"主图建议","title":"原文标题(一字不改)","body":"原文正文(一字不改)"'
        f"}}]\n\n待拆解原文：\n{raw}"
    )
    try:
        res = await call_gemini_with_fallback(
            parts=[{"text": user_prompt}],
            system_instruction=sys_prompt,
            model_chain=cfg["modelChain"],
            api_key=api_key,
            json_mode=True,
            temperature=0.0,
        )
        items = json.loads(res["text"])
        if not isinstance(items, list):
            items = [items]
        return {"items": items, "modelUsed": res["modelUsed"], "fellBack": res["fellBack"]}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 拆解失败: {exc}")


@app.post("/api/ai/generate-draft")
async def ai_generate_draft(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    raw = str(payload.get("rawText") or "").strip()
    resort = str(payload.get("resort") or "Auto")
    cat = str(payload.get("category") or "政策与票务")
    prod_plain = str(payload.get("productPlain") or "")
    platform = str(payload.get("platform") or "both")
    if not raw:
        raise HTTPException(status_code=400, detail="请先粘贴定时任务情报或选题内容")

    cfg = store.get_config()
    anchors = store.list_anchors()
    effective_sys = build_effective_system_prompt(cfg["systemPrompt"], anchors)
    api_key = store.get_gemini_api_key()

    xhs_schema = (
        "null"
        if platform == "xianyu"
        else '{ "title": "小红书标题", "coverSuggestion": "原生官网截图红框封面建议", "body": "350-550字V1/V2去广告正文+标签" }'
    )
    xy_schema = (
        "null"
        if platform == "xhs"
        else '{ "title": "闲鱼商品标题", "coverSuggestion": "闲鱼配图建议", "body": "清晰交易向闲鱼正文" }'
    )
    platform_label = "小红书 + 闲鱼" if platform == "both" else ("仅小红书" if platform == "xhs" else "仅闲鱼")

    user_prompt = f"""请严格遵守系统指令（含标杆范文锚点），根据以下原始情报生成高质量草稿。
【原始情报/选题】：
{raw}

【目标参数】：
- 目标雪场：{"请从情报中挑选最炸裂的 1 个雪场" if resort == "Auto" else resort}
- 内容类型：{cat}
- 本篇需要自然介绍的产品（务必用大白话讲清，严禁出现任何字母代号）：{prod_plain}
- 需要生成的平台：{platform_label}

请返回严格 JSON 格式：
{{
  "resortName": "最终选定的雪场名",
  "xhs": {xhs_schema},
  "xianyu": {xy_schema}
}}"""

    try:
        res = await call_gemini_with_fallback(
            parts=[{"text": user_prompt}],
            system_instruction=effective_sys,
            model_chain=cfg["modelChain"],
            api_key=api_key,
            json_mode=True,
        )
        parsed = json.loads(res["text"])
        return {**parsed, "modelUsed": res["modelUsed"], "fellBack": res["fellBack"]}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {exc}")


@app.post("/api/ai/viral-analyze")
async def ai_viral_analyze(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    viral_data = payload.get("viral") or {}
    images = payload.get("images") or []
    cfg = store.get_config()
    anchors = store.list_anchors()
    effective_sys = build_effective_system_prompt(cfg["systemPrompt"], anchors)
    api_key = store.get_gemini_api_key()

    parts: list[dict[str, Any]] = [
        {
            "text": (
                "请分析以下爆款数据并生成下一篇严格符合系统指令（含标杆范文锚点）的小红书迭代稿，返回严格 JSON：\n"
                f"{json.dumps(viral_data, ensure_ascii=False)}\n"
                'JSON结构：{ "diagnosis": "漏斗诊断与爆款公式", "nextDraft": { "coverSuggestion": "原生红框封面建议", "title": "新标题", "body": "350-550字正文，严禁出现内部代号" } }'
            )
        }
    ]
    for img in images[:3]:
        b64 = img.get("base64")
        if b64:
            parts.append({"inlineData": {"mimeType": img.get("mimeType", "image/jpeg"), "data": b64}})

    try:
        res = await call_gemini_with_fallback(
            parts=parts,
            system_instruction=effective_sys,
            model_chain=cfg["modelChain"],
            api_key=api_key,
            json_mode=True,
        )
        parsed = json.loads(res["text"])
        return {**parsed, "modelUsed": res["modelUsed"], "fellBack": res["fellBack"]}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 爆款拆解失败: {exc}")
