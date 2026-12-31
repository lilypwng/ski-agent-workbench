from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .ai_service import (
    build_effective_system_prompt,
    build_products_prompt_block,
    call_gemini_with_fallback,
)
from .auth import (
    AuthUser,
    get_current_user,
    is_auth_enabled,
    require_admin,
    require_admin_or_ingest_token,
    require_member,
)
from .compliance import inspect_text
from .config import ASSETS_DIR, FIREBASE_CLIENT_CONFIG, UPLOAD_DIR, WEB_DIR
from .db import store
from .events import broker
from .ins_parser import download_ins_image_bytes, parse_public_ins_post
from .seed_data import SEED_PRODUCTS

logger = logging.getLogger("ski_workbench")

app = FastAPI(
    title="北美滑雪研究所｜多人在线工作台 API",
    version="4.4.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")

_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="16" fill="#0284c7"/>'
    '<path d="M12 46 L28 20 L38 35 L44 26 L52 46 Z" fill="#ffffff"/>'
    "</svg>"
)


@app.on_event("startup")
def on_startup() -> None:
    try:
        store.init_and_seed()
    except Exception as exc:
        logger.warning("Startup init_and_seed deferred: %s", exc)


def _save_base64_image(b64_data: str, prefix: str = "cover", uploaded_by_uid: str = "") -> str:
    """Persist a base64 or data-URL image via the active store and return its /uploads/... URL."""
    raw = b64_data.strip()
    ext = ".png"
    if raw.startswith("data:") and "," in raw:
        header, raw = raw.split(",", 1)
        if "jpeg" in header or "jpg" in header:
            ext = ".jpg"
        elif "webp" in header:
            ext = ".webp"
    binary = base64.b64decode(raw)
    saved = store.save_upload(binary, ext=ext, prefix=prefix, uploaded_by_uid=uploaded_by_uid)
    return saved["url"]


@app.get("/")
def serve_index() -> FileResponse:
    index_path = WEB_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="web/index.html not found")
    return FileResponse(
        str(index_path),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/favicon.ico")
def serve_favicon() -> Response:
    return Response(
        content=_FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/firebase-applet-config.json")
def serve_firebase_client_config() -> JSONResponse:
    if not FIREBASE_CLIENT_CONFIG:
        return JSONResponse(status_code=404, content={"detail": "Firebase client config not configured"})
    public_keys = (
        "apiKey",
        "appId",
        "authDomain",
        "messagingSenderId",
        "projectId",
        "projectNumber",
        "storageBucket",
        "firestoreDatabaseId",
    )
    payload = {k: FIREBASE_CLIENT_CONFIG[k] for k in public_keys if k in FIREBASE_CLIENT_CONFIG}
    return JSONResponse(content=payload, headers={"Cache-Control": "no-cache"})


@app.get("/uploads/{filename}")
def serve_uploaded_image(filename: str) -> Response:
    safe_name = Path(filename).name
    if safe_name != filename or ".." in filename:
        raise HTTPException(status_code=400, detail="无效的文件名")

    local_path = UPLOAD_DIR / safe_name
    if local_path.exists() and local_path.is_file():
        mime, _ = mimetypes.guess_type(str(local_path))
        return Response(
            content=local_path.read_bytes(),
            media_type=mime or "image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    stored = store.get_upload(safe_name)
    if stored is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    content, mime = stored
    return Response(
        content=content,
        media_type=mime,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/health")
def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "storage": store.mode,
        "authEnabled": is_auth_enabled(),
        "onlineCount": broker.online_count,
        "version": "4.4.1",
    }


# ==================== AUTH & USER PROFILE ====================

@app.get("/api/me")
def get_me(user: AuthUser = Depends(get_current_user)) -> dict[str, Any]:
    return {
        **user.to_dict(),
        "authEnabled": is_auth_enabled(),
        "storageMode": store.mode,
    }


@app.put("/api/me")
def update_me(
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    new_name = str(payload.get("displayName") or "").strip()
    if not new_name or len(new_name) > 60:
        raise HTTPException(status_code=400, detail="昵称长度需在 1-60 字之间")
    store.update_user_display_name(user.uid, new_name)
    return {
        **user.to_dict(),
        "displayName": new_name,
    }


# ==================== BOOTSTRAP & SSE ====================

@app.get("/api/bootstrap")
def bootstrap_data(user: AuthUser = Depends(require_member)) -> dict[str, Any]:
    store.init_and_seed()
    cfg = store.get_config()
    if user.role == "admin":
        safe_cfg = {
            **cfg,
            "ingestToken": store.get_ingest_token(),
        }
        intel = store.list_intel()
        anchors = store.list_anchors()
    else:
        safe_cfg = {
            "hasApiKey": cfg.get("hasApiKey", False),
            "storageMode": cfg.get("storageMode", store.mode),
        }
        intel = []
        anchors = []

    return {
        "me": user.to_dict(),
        "posts": store.list_posts(),
        "intel": intel,
        "virals": store.list_virals(),
        "scripts": store.list_scripts(),
        "sopModules": store.list_sop(),
        "anchors": anchors,
        "products": store.list_products(),
        "media": store.list_media(),
        "config": safe_cfg,
        "onlineCount": broker.online_count,
    }


@app.get("/api/events")
async def sse_events(
    request: Request,
    _user: AuthUser = Depends(require_member),
) -> StreamingResponse:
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


# ==================== ADMIN: ALLOWED AGENTS & INGEST TOKEN ====================

@app.get("/api/admin/agents")
def list_agents(_admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    return {
        "agents": store.list_allowed_agents(),
    }


@app.post("/api/admin/agents")
def add_or_update_agent(
    payload: dict[str, Any] = Body(...),
    admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    email = str(payload.get("email") or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="请输入有效的代理 Google 邮箱")
    display_name = str(payload.get("displayName") or "").strip()
    note = str(payload.get("note") or "").strip()
    saved = store.upsert_allowed_agent(
        email=email,
        display_name=display_name,
        note=note,
        added_by_uid=admin.uid,
    )
    return saved


@app.delete("/api/admin/agents/{email:path}")
def remove_agent(
    email: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_allowed_agent(email)
    if not ok:
        raise HTTPException(status_code=404, detail="该代理邮箱不在白名单中")
    return {"deleted": True, "email": email.strip().lower()}


@app.post("/api/admin/ingest-token/rotate")
def rotate_ingest_token(_admin: AuthUser = Depends(require_admin)) -> dict[str, str]:
    return {"ingestToken": store.rotate_ingest_token()}


# ==================== POSTS (XHS & XIANYU) ====================

@app.get("/api/posts")
def list_posts(
    platform: str | None = None,
    _user: AuthUser = Depends(require_member),
) -> list[dict[str, Any]]:
    items = store.list_posts()
    if platform:
        items = [p for p in items if p.get("platform") == platform]
    return items


@app.post("/api/posts")
async def create_or_save_post(
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    if user.role != "admin":
        # Agents can only update metrics on posts they have already claimed
        post_id = str(payload.get("id") or "").strip()
        if not post_id:
            raise HTTPException(status_code=403, detail="仅主理人可新建帖子")
        existing = store.get_post(post_id)
        if not existing:
            raise HTTPException(status_code=404, detail="帖子不存在")
        is_claimer = (
            (existing.get("claimedByUid") and existing.get("claimedByUid") == user.uid)
            or (not existing.get("claimedByUid") and existing.get("claimedBy") == user.display_name)
        )
        if not is_claimer:
            raise HTTPException(status_code=403, detail="代理仅可为自己已认领的帖子填报复盘数据")
        updated_payload = {**existing, "metrics": payload.get("metrics") or {}}
        saved = store.upsert_post(updated_payload)
        await broker.broadcast("posts", "upsert", saved["id"])
        return saved

    if not payload.get("title") or not payload.get("body"):
        raise HTTPException(status_code=400, detail="title 与 body 不能为空")
    saved = store.upsert_post(payload)
    await broker.broadcast("posts", "upsert", saved["id"])
    return saved


@app.put("/api/posts/{post_id}")
async def update_post(
    post_id: str,
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    payload["id"] = post_id
    return await create_or_save_post(payload, user=user)


@app.delete("/api/posts/{post_id}")
async def delete_post(
    post_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_post(post_id)
    if not ok:
        raise HTTPException(status_code=404, detail="帖子不存在或已被删除")
    await broker.broadcast("posts", "delete", post_id)
    return {"deleted": True, "id": post_id}


@app.post("/api/posts/{post_id}/claim")
async def claim_post(
    post_id: str,
    payload: dict[str, Any] = Body(default={}),
    user: AuthUser = Depends(require_member),
) -> JSONResponse:
    requested_name = str(payload.get("agentName") or "").strip()
    agent_name = requested_name if (user.role == "admin" and requested_name) else user.display_name
    if not agent_name:
        raise HTTPException(status_code=400, detail="请先设置当前代理昵称")
    status, post = store.claim_post(post_id, agent_name, agent_uid=user.uid)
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
async def release_post(
    post_id: str,
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    existing = store.get_post(post_id)
    if not existing:
        raise HTTPException(status_code=404, detail="该内容不存在")
    if user.role != "admin":
        is_claimer = (
            (existing.get("claimedByUid") and existing.get("claimedByUid") == user.uid)
            or (not existing.get("claimedByUid") and existing.get("claimedBy") == user.display_name)
        )
        if not is_claimer:
            raise HTTPException(status_code=403, detail="仅认领本人或主理人可释放该内容")
    post = store.release_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="该内容不存在")
    await broker.broadcast("posts", "release", post_id)
    return post


@app.post("/api/posts/batch")
async def batch_ingest_posts(
    payload: Any = Body(...),
    actor: AuthUser = Depends(require_admin_or_ingest_token),
) -> dict[str, Any]:
    """
    Standard local & automation ingestion endpoint.
    Accepts either {"posts": [...], "strictCompliance": false} or a raw JSON list [...].
    Supports optional coverImageBase64 to automatically persist cover PNG/JPG in the active store.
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

        platform = "xianyu" if raw.get("platform") == "xianyu" else "xhs"
        chk = inspect_text(f"{title}\n{body}", title=title, platform=platform)
        if strict and not chk["ok"]:
            raise HTTPException(
                status_code=422,
                detail=f"第 {idx + 1} 条「{title[:20]}」合规校验未通过: {chk}",
            )

        cover_url = str(raw.get("coverImageUrl") or "").strip()
        if raw.get("coverImageBase64"):
            cover_url = _save_base64_image(
                str(raw["coverImageBase64"]),
                prefix="batch-cover",
                uploaded_by_uid=actor.uid,
            )

        platform = "xianyu" if raw.get("platform") == "xianyu" else "xhs"
        resort = str(raw.get("resort") or "Epic").strip()
        category = str(raw.get("category") or "政策与票务").strip()
        post_date = str(raw.get("date") or today).strip()
        post_obj: dict[str, Any] = {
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
            "title": title,
            "body": body,
            "claimedBy": raw.get("claimedBy", ""),
            "claimedByUid": raw.get("claimedByUid", ""),
            "claimedAt": raw.get("claimedAt", ""),
            "metrics": raw.get("metrics") or {},
        }
        if cover_url or "coverImageUrl" in raw:
            post_obj["coverImageUrl"] = cover_url
        if isinstance(raw.get("galleryUrls"), list):
            post_obj["galleryUrls"] = raw["galleryUrls"]
        if isinstance(raw.get("galleryItems"), list):
            post_obj["galleryItems"] = raw["galleryItems"]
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
def list_intel(_admin: AuthUser = Depends(require_admin)) -> list[dict[str, Any]]:
    return store.list_intel()


@app.post("/api/intel")
async def create_intel(
    payload: dict[str, Any] = Body(...),
    _actor: AuthUser = Depends(require_admin_or_ingest_token),
) -> dict[str, Any]:
    saved = store.upsert_intel(payload)
    await broker.broadcast("intel", "upsert", saved["id"])
    return saved


@app.delete("/api/intel/{intel_id}")
async def delete_intel(
    intel_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_intel(intel_id)
    if not ok:
        raise HTTPException(status_code=404, detail="情报记录不存在")
    await broker.broadcast("intel", "delete", intel_id)
    return {"deleted": True, "id": intel_id}


# ==================== VIRALS ====================

@app.get("/api/virals")
def list_virals(_user: AuthUser = Depends(require_member)) -> list[dict[str, Any]]:
    return store.list_virals()


@app.post("/api/virals")
async def create_viral(
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    enriched = {
        **payload,
        "submittedByUid": user.uid,
        "submittedByName": user.display_name,
    }
    saved = store.upsert_viral(enriched)
    await broker.broadcast("virals", "upsert", saved["id"])
    return saved


@app.delete("/api/virals/{viral_id}")
async def delete_viral(
    viral_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_viral(viral_id)
    if not ok:
        raise HTTPException(status_code=404, detail="复盘记录不存在")
    await broker.broadcast("virals", "delete", viral_id)
    return {"deleted": True, "id": viral_id}


# ==================== SCRIPTS ====================

@app.get("/api/scripts")
def list_scripts(_user: AuthUser = Depends(require_member)) -> list[dict[str, Any]]:
    return store.list_scripts()


@app.post("/api/scripts")
async def create_script(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    if not payload.get("title") or not payload.get("content"):
        raise HTTPException(status_code=400, detail="title 与 content 不能为空")
    saved = store.upsert_script(payload)
    await broker.broadcast("scripts", "upsert", saved["id"])
    return saved


@app.put("/api/scripts/{script_id}")
async def update_script(
    script_id: str,
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    payload["id"] = script_id
    saved = store.upsert_script(payload)
    await broker.broadcast("scripts", "upsert", script_id)
    return saved


@app.patch("/api/scripts/{script_id}/star")
async def toggle_script_star(
    script_id: str,
    payload: dict[str, Any] | None = Body(default=None),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    in_sop = payload.get("inSop") if isinstance(payload, dict) and "inSop" in payload else None
    updated = store.toggle_script_star(script_id, in_sop=in_sop)
    if not updated:
        raise HTTPException(status_code=404, detail="话术不存在")
    await broker.broadcast("scripts", "star", script_id)
    return updated


@app.delete("/api/scripts/{script_id}")
async def delete_script(
    script_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_script(script_id)
    if not ok:
        raise HTTPException(status_code=404, detail="话术不存在")
    await broker.broadcast("scripts", "delete", script_id)
    return {"deleted": True, "id": script_id}


# ==================== SOP ====================

@app.get("/api/sop")
def list_sop(_user: AuthUser = Depends(require_member)) -> list[dict[str, Any]]:
    return store.list_sop()


@app.put("/api/sop/{sop_id}")
async def update_sop(
    sop_id: str,
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    updated = store.update_sop(sop_id, payload.get("title"), str(payload.get("content") or ""))
    if not updated:
        raise HTTPException(status_code=404, detail="SOP 模块不存在")
    await broker.broadcast("sop", "upsert", sop_id)
    return updated


@app.get("/api/sop/export")
def export_sop_markdown(_user: AuthUser = Depends(require_member)) -> Response:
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


# ==================== ANCHORS, PRODUCTS & CONFIG ====================

@app.get("/api/products")
def list_products(_user: AuthUser = Depends(require_member)) -> list[dict[str, Any]]:
    return store.list_products()


@app.post("/api/products")
async def create_product(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    if not str(payload.get("code") or "").strip() or not str(payload.get("plain") or "").strip():
        raise HTTPException(status_code=400, detail="产品内部编号与对外大白话翻译不能为空")
    saved = store.upsert_product(payload)
    await broker.broadcast("products", "upsert", saved["id"])
    return saved


@app.put("/api/products/{product_id}")
async def update_product(
    product_id: str,
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    payload["id"] = product_id
    saved = store.upsert_product(payload)
    await broker.broadcast("products", "upsert", product_id)
    return saved


@app.delete("/api/products/{product_id}")
async def delete_product(
    product_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_product(product_id)
    if not ok:
        raise HTTPException(status_code=404, detail="产品不存在或已被删除")
    await broker.broadcast("products", "delete", product_id)
    return {"deleted": True, "id": product_id}


# ==================== MEDIA ASSET LIBRARY ====================

@app.get("/api/media")
def list_media(
    resort: str = Query(default=""),
    sourceType: str = Query(default=""),
    _user: AuthUser = Depends(require_member),
) -> list[dict[str, Any]]:
    items = store.list_media()
    if resort:
        items = [x for x in items if str(x.get("resort") or "").lower() == resort.lower()]
    if sourceType:
        items = [x for x in items if str(x.get("sourceType") or "") == sourceType]
    return items


@app.post("/api/media")
async def register_media(
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    if not str(payload.get("url") or "").strip():
        raise HTTPException(status_code=400, detail="素材图片 URL 不能为空")
    payload.setdefault("uploadedBy", user.display_name or user.email)
    saved = store.upsert_media(payload)
    await broker.broadcast("media", "upsert", saved["id"])
    return saved


@app.post("/api/media/upload")
async def upload_media_asset(
    file: UploadFile = File(...),
    resort: str = Query(default="通用"),
    sourceType: str = Query(default="own_photo"),
    title: str = Query(default=""),
    licenseNote: str = Query(default=""),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    suffix = Path(file.filename or "photo.jpg").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        suffix = ".jpg"
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片大小不能超过 10MB")
    try:
        saved_img = store.save_upload(content, ext=suffix, prefix="media", uploaded_by_uid=user.uid)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    asset = store.upsert_media(
        {
            "resort": resort.strip() or "通用",
            "sourceType": sourceType.strip() or "own_photo",
            "title": title.strip() or Path(file.filename or "实拍素材").stem,
            "url": saved_img["url"],
            "licenseNote": licenseNote.strip() or ("自有实拍素材" if sourceType == "own_photo" else ""),
            "uploadedBy": user.display_name or user.email,
        }
    )
    await broker.broadcast("media", "upsert", asset["id"])
    return asset


def _append_subimages_to_post_record(
    existing: dict[str, Any],
    new_items: list[dict[str, str]],
) -> dict[str, Any]:
    """
    Non-destructively append candidate sub-images to a post's gallery without overwriting
    its primary official red-box coverImageUrl.
    """
    orig_cover = str(existing.get("coverImageUrl") or "").strip()
    cur_items: list[dict[str, str]] = [
        {
            "url": str(it.get("url") or "").strip(),
            "label": str(it.get("label") or "").strip(),
            "sourceType": str(it.get("sourceType") or "").strip(),
        }
        for it in (existing.get("galleryItems") or [])
        if isinstance(it, dict) and str(it.get("url") or "").strip()
    ]
    item_urls = {x["url"] for x in cur_items}

    # Ensure primary red-box cover and any legacy galleryUrls are represented in galleryItems
    if orig_cover and orig_cover not in item_urls:
        cur_items.insert(
            0,
            {
                "url": orig_cover,
                "label": "🔴 官网红框主图",
                "sourceType": "redbox_cover",
            },
        )
        item_urls.add(orig_cover)

    for idx_u, legacy_u in enumerate(existing.get("galleryUrls") or [], start=1):
        u_clean = str(legacy_u or "").strip()
        if u_clean and u_clean not in item_urls:
            cur_items.append(
                {
                    "url": u_clean,
                    "label": f"备选副图 #{idx_u}",
                    "sourceType": "own_photo",
                }
            )
            item_urls.add(u_clean)

    for ni in new_items:
        u_new = str(ni.get("url") or "").strip()
        if u_new and u_new not in item_urls:
            cur_items.append(
                {
                    "url": u_new,
                    "label": str(ni.get("label") or "备选副图").strip(),
                    "sourceType": str(ni.get("sourceType") or "ins_ref").strip(),
                }
            )
            item_urls.add(u_new)

    final_cover = orig_cover or (cur_items[0]["url"] if cur_items else "")
    final_urls = [x["url"] for x in cur_items]
    return store.upsert_post(
        {
            **existing,
            "coverImageUrl": final_cover,
            "galleryUrls": final_urls,
            "galleryItems": cur_items,
        }
    )


@app.post("/api/posts/{post_id}/gallery")
async def mutate_post_gallery(
    post_id: str,
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    """
    Allow any approved team member (admin or agent) to add/remove candidate sub-images
    on a post's '封面建议与副图自选区' without overwriting the post's red-box cover or copy.
    """
    existing = store.get_post(post_id)
    if not existing:
        raise HTTPException(status_code=404, detail="帖子不存在")

    updated_post = existing
    action = str(payload.get("action") or "").strip().lower()
    add_items_raw = list(payload.get("addItems") or []) if isinstance(payload.get("addItems"), list) else []
    if action == "add" and str(payload.get("url") or "").strip():
        add_items_raw.append(
            {
                "url": str(payload.get("url") or "").strip(),
                "label": str(payload.get("label") or "备选副图").strip(),
                "sourceType": str(payload.get("sourceType") or "own_photo").strip(),
            }
        )
    if add_items_raw:
        clean_adds = [
            {
                "url": str(x.get("url") or "").strip(),
                "label": str(x.get("label") or "备选副图").strip(),
                "sourceType": str(x.get("sourceType") or "own_photo").strip(),
            }
            for x in add_items_raw
            if isinstance(x, dict) and str(x.get("url") or "").strip()
        ]
        if clean_adds:
            updated_post = _append_subimages_to_post_record(updated_post, clean_adds)

    remove_url = str(payload.get("removeUrl") or (payload.get("url") if action == "remove" else "") or "").strip()
    if remove_url:
        orig_cover = str(updated_post.get("coverImageUrl") or "").strip()
        if remove_url == orig_cover and user.role != "admin":
            raise HTTPException(status_code=403, detail="主封面仅主理人可移除或替换，代理可自由勾选/取消勾选发送")
        rem_urls = [u for u in (updated_post.get("galleryUrls") or []) if u != remove_url]
        rem_items = [
            it
            for it in (updated_post.get("galleryItems") or [])
            if isinstance(it, dict) and it.get("url") != remove_url
        ]
        new_cover = orig_cover
        if remove_url == orig_cover:
            new_cover = rem_urls[0] if rem_urls else ""
        updated_post = store.upsert_post(
            {
                **updated_post,
                "coverImageUrl": new_cover,
                "galleryUrls": rem_urls,
                "galleryItems": rem_items,
            }
        )

    if user.role == "admin":
        if "setCoverUrl" in payload and str(payload.get("setCoverUrl") or "").strip():
            new_cov = str(payload["setCoverUrl"]).strip()
            updated_post = _append_subimages_to_post_record(
                updated_post,
                [{"url": new_cov, "label": "主封面", "sourceType": "own_photo"}],
            )
            reordered_urls = [new_cov] + [u for u in (updated_post.get("galleryUrls") or []) if u != new_cov]
            updated_post = store.upsert_post({**updated_post, "coverImageUrl": new_cov, "galleryUrls": reordered_urls})
        if "coverSuggestion" in payload:
            updated_post = store.upsert_post(
                {**updated_post, "coverSuggestion": str(payload.get("coverSuggestion") or "").strip()}
            )

    await broker.broadcast("posts", "upsert", post_id)
    return updated_post


@app.post("/api/media/parse-ins")
async def parse_and_import_ins_link(
    payload: dict[str, Any] = Body(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    """
    WeChat-mini-program-style Instagram share-link HD image extractor:
    Accepts any copied Instagram post share link/text, extracts watermark-free HD images
    from Instagram's official public embed endpoint, persists them into /uploads/...,
    registers them in the Media Library, and optionally appends them into a post's
    '封面建议与副图选取区域' without touching its official red-box cover.
    """
    raw_url = str(payload.get("url") or "").strip()
    resort = str(payload.get("resort") or "").strip() or "通用"
    post_id = str(payload.get("postId") or "").strip()
    attach_to_post = bool(payload.get("attachToPost", bool(post_id)))
    save_to_library = bool(payload.get("saveToLibrary", True))

    target_post = None
    if post_id and attach_to_post:
        target_post = store.get_post(post_id)
        if not target_post:
            raise HTTPException(status_code=404, detail="目标帖子不存在")
        if resort == "通用" and target_post.get("resort"):
            resort = str(target_post["resort"])

    try:
        parsed = await asyncio.to_thread(parse_public_ins_post, raw_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"解析 Instagram 公开链接失败: {exc}")

    shortcode = parsed["shortcode"]
    author = parsed.get("author") or "ins"
    canonical_url = parsed["canonicalUrl"]
    saved_assets: list[dict[str, Any]] = []
    saved_images_meta: list[dict[str, Any]] = []
    new_gallery_items: list[dict[str, str]] = []

    for img_info in parsed["images"]:
        idx = img_info["index"]
        try:
            raw_bytes, ext = await asyncio.to_thread(download_ins_image_bytes, img_info["remoteUrl"])
            up = store.save_upload(raw_bytes, ext=ext, prefix="ins", uploaded_by_uid=user.uid)
        except Exception as exc:
            logger.warning("Failed to download/persist INS image #%s (%s): %s", idx, shortcode, exc)
            continue

        label_tag = f"📸 INS高清副图 @{author}" if parsed["imageCount"] == 1 else f"📸 INS高清副图 #{idx} (@{author})"
        asset_doc = {
            "resort": resort,
            "sourceType": "ins_ref",
            "title": f"INS无水印图 @{author} #{idx} ({shortcode})",
            "url": up["url"],
            "licenseNote": f"INS链接提取 ({canonical_url}) · 仅供封面建议与副图选图参考，发帖请确认无Vail/Epic官方Logo",
            "uploadedBy": user.display_name or user.email or "INS链接提取",
        }
        if save_to_library:
            asset_doc = store.upsert_media(asset_doc)
        saved_assets.append(asset_doc)
        saved_images_meta.append(
            {
                "index": idx,
                "url": up["url"],
                "width": img_info.get("width") or 1080,
                "height": img_info.get("height") or 0,
            }
        )
        new_gallery_items.append(
            {
                "url": up["url"],
                "label": label_tag,
                "sourceType": "ins_ref",
            }
        )

    if not saved_assets:
        raise HTTPException(status_code=502, detail="已识别 INS 帖子，但下载高清原图失败，请稍后重试或直接在本地使用 scripts/ins_parser.py")

    if save_to_library:
        await broker.broadcast("media", "batch_upsert", ",".join(str(a.get("id") or "") for a in saved_assets))

    updated_post = None
    if target_post and attach_to_post and new_gallery_items:
        updated_post = _append_subimages_to_post_record(target_post, new_gallery_items)
        await broker.broadcast("posts", "upsert", target_post["id"])

    return {
        "shortcode": shortcode,
        "canonicalUrl": canonical_url,
        "author": author,
        "authorUsername": author,
        "caption": parsed.get("caption", ""),
        "count": len(saved_assets),
        "images": saved_images_meta,
        "assets": saved_assets,
        "savedMedia": saved_assets,
        "post": updated_post,
        "updatedPost": updated_post,
    }


@app.delete("/api/media/{media_id}")
async def delete_media(
    media_id: str,
    _user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    ok = store.delete_media(media_id)
    if not ok:
        raise HTTPException(status_code=404, detail="素材不存在或已被删除")
    await broker.broadcast("media", "delete", media_id)
    return {"deleted": True, "id": media_id}


@app.get("/api/anchors")
def list_anchors(_admin: AuthUser = Depends(require_admin)) -> list[dict[str, Any]]:
    return store.list_anchors()


@app.post("/api/anchors")
async def create_anchor(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    saved = store.upsert_anchor(payload)
    await broker.broadcast("anchors", "upsert", saved["id"])
    return saved


@app.put("/api/anchors/{anchor_id}")
async def update_anchor(
    anchor_id: str,
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    payload["id"] = anchor_id
    saved = store.upsert_anchor(payload)
    await broker.broadcast("anchors", "upsert", anchor_id)
    return saved


@app.delete("/api/anchors/{anchor_id}")
async def delete_anchor(
    anchor_id: str,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    ok = store.delete_anchor(anchor_id)
    if not ok:
        raise HTTPException(status_code=404, detail="范文锚点不存在")
    await broker.broadcast("anchors", "delete", anchor_id)
    return {"deleted": True, "id": anchor_id}


@app.get("/api/config")
def get_config(_admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    return {
        **store.get_config(),
        "ingestToken": store.get_ingest_token(),
    }


@app.put("/api/config")
async def update_config(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    updated = store.update_config(
        system_prompt=payload.get("systemPrompt"),
        model_chain=payload.get("modelChain"),
        gemini_api_key=payload.get("geminiApiKey"),
    )
    await broker.broadcast("config", "update", "prompt_kernel")
    return {
        **updated,
        "ingestToken": store.get_ingest_token(),
    }


# ==================== UPLOADS & COMPLIANCE ====================

@app.post("/api/uploads")
async def upload_image(
    file: UploadFile = File(...),
    user: AuthUser = Depends(require_member),
) -> dict[str, str]:
    suffix = Path(file.filename or "upload.png").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        suffix = ".png"
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片大小不能超过 10MB")
    try:
        saved = store.save_upload(content, ext=suffix, prefix="img", uploaded_by_uid=user.uid)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    return {"url": saved["url"], "filename": saved["filename"]}


@app.post("/api/compliance/check")
def check_compliance(
    payload: dict[str, Any] = Body(...),
    _user: AuthUser = Depends(require_member),
) -> dict[str, Any]:
    return inspect_text(str(payload.get("text") or ""))


# ==================== AI PROXY ENDPOINTS (ADMIN ONLY) ====================

@app.post("/api/ai/direct-parse")
async def ai_direct_parse(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    raw = str(payload.get("rawText") or "").strip()
    target = str(payload.get("target") or "auto")
    def_resort = str(payload.get("defaultResort") or "自动识别")
    def_prod = str(payload.get("defaultProduct") or "B+C")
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
        '请返回 JSON 数组：[{"platform":"xhs"|"xianyu","resort":"雪场名","category":"政策与票务"|"每日雪况"|"攻略种草",'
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
async def ai_generate_draft(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    raw = str(payload.get("rawText") or "").strip()
    resort = str(payload.get("resort") or "Auto")
    cat = str(payload.get("category") or "政策与票务")
    prod_plain = str(payload.get("productPlain") or "")
    platform = str(payload.get("platform") or "both")
    if not raw:
        raise HTTPException(status_code=400, detail="请先粘贴定时任务情报或选题内容")

    cfg = store.get_config()
    anchors = store.list_anchors()
    products = store.list_products()
    effective_sys = build_effective_system_prompt(cfg["systemPrompt"], anchors, products=products)
    api_key = store.get_gemini_api_key()

    xhs_schema = (
        "null"
        if platform == "xianyu"
        else '{ "title": "严格≤20字的小红书标题(含标点Emoji绝不超20字)", "coverSuggestion": "原生官网截图红框封面建议(零官方图标)", "body": "350-500字V1/V2去广告正文+标签" }'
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
async def ai_viral_analyze(
    payload: dict[str, Any] = Body(...),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    viral_data = payload.get("viral") or {}
    images = payload.get("images") or []
    cfg = store.get_config()
    anchors = store.list_anchors()
    products = store.list_products()
    effective_sys = build_effective_system_prompt(cfg["systemPrompt"], anchors, products=products)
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


# ==================== AUTOMATED DAILY PIPELINE: BRIEFING & COMPLIANT POSTS ====================

@app.post("/api/ingest/daily-briefing")
async def generate_daily_ops_briefing(
    payload: dict[str, Any] = Body(default={}),
    _actor: AuthUser = Depends(require_admin_or_ingest_token),
) -> dict[str, Any]:
    """
    Search past-24h web & social dynamics (via Gemini Google Search Grounding) + combine today's
    scraped Epic resort snow conditions to produce the 4-part Operations & Acquisition Briefing.
    """
    store.init_and_seed()
    force = bool(payload.get("force", False))
    intel_list = store.list_intel()
    snow_intel = next((x for x in intel_list if not str(x.get("id", "")).startswith("briefing-")), None)
    target_date = str(
        payload.get("date")
        or (snow_intel.get("date") if snow_intel else "")
        or datetime.now().strftime("%Y-%m-%d")
    ).strip()
    briefing_id = f"briefing-{target_date}"

    if not force:
        existing = next((x for x in intel_list if x.get("id") == briefing_id), None)
        if existing:
            return {"skipped": True, "briefing": existing}

    cfg = store.get_config()
    api_key = store.get_gemini_api_key()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="尚未在工作台「⚙️ API配置」中设置有效的 Gemini API Key，无法自动生成每日运营与获客简报。",
        )

    snow_context = (
        f"【工作台已实采的当日 P1/P2 雪场官网雪况（{snow_intel.get('fetchTime', '')}）】：\n{snow_intel.get('resortsText', '')}"
        if snow_intel
        else "（今日尚未运行雪场官网爬虫，请直接结合 Google 实时搜索核实当日雪况）"
    )
    top_virals = store.list_virals()[:4]
    products_context = "\n" + build_products_prompt_block(store.list_products())
    viral_context = (
        "\n【本账号已验证真实爆款数据基准（选题与标题必须复刻以下高CTR/高评论基因）】：\n"
        + "\n".join(
            f"- 《{v.get('title', '')}》（观看 {v.get('metrics', {}).get('views', '-')} / CTR {v.get('metrics', {}).get('ctr', '-')} / 评 {v.get('metrics', {}).get('comments', '-')}）：{v.get('notes', '')}"
            for v in top_virals
        )
        if top_virals
        else ""
    )

    briefing_prompt = f"""今天是 {target_date}。请检索过去 24–48 小时与「北美滑雪研究所」小红书账号运营相关的最新全网公开动态，并结合下方实采雪况与本号历史爆款基准，输出一份可直接供 Antigravity 高阶模型（Neon / Carbon）精撰成稿的《每日纯雪票运营与获客简报》（核心边界：目前只做北美纯雪票——主力为合作旅行社及雪场特惠雪票通道[官方邮件发二维码到客户本人邮箱、雪场自助取卡机扫码取卡直上缆车、无需持卡人陪刷]，辅以极少量剩余官方 Epic Friend Ticket 亲友票余量；**严禁提及酒店预订、住宿、酒票打包套餐或「房态」**）：

{snow_context}{products_context}{viral_context}

请严格按以下 4 大板块输出高密度前线情报（拒绝空话，未查实数据一律标「未获取」）：
1）【Vail 及美国 Epic Pass 热门雪场最新雪况、降雪动态 + Peak Dates / Epic Friend Ticket 计费预约规则热点 + 官网窗口价与进山实操干货】
   - 汇总 Vail、Whistler、Park City、Breckenridge、Beaver Creek、Heavenly、Kirkwood、Northstar、Stowe 等最新降雪、雪质与开道亮点。
   - 梳理 Epic 雪季 Restricted Peak Dates（12/26-31、1/16 MLK、2/13-14 总统日等）与 **Epic Friend Ticket 计费规则、预约流程、退改截止时间（最后一天 17:00 MT）及核验规则的最新动态或雪友讨论热点**。
   - 补充实操刚需：核心雪场未来 3–5 天成人单日官网窗口参考原价、科州 I-70 / 太浩湖 I-80 & Hwy 50 / 温哥华 Hwy 99 进山路况与大风停运预警、热门车场预约与 4 人拼车规则。
2）【小红书近期北美滑雪、留学生滑雪组局、雪票优惠的热门选题与高频搜索词】
   - 梳理过去 24–48 小时小红书平台关于北美滑雪、留学生滑雪组局、雪票优惠的热门讨论切口（含 Reddit / 小红书近期“租季卡闸机平板抓包封号”“买陌生人亲友票踩坑”“黑卡锁票”等真实避坑案例）。
   - 提炼 10–15 个当前时间节点北美留学生及华人雪友的小红书高频搜索词，并结合寒假/长周末节点给出提前 1–3 天锁票（不接当天急单）的切入提醒。
3）【小红书最新关于私信/评论区引流、票务交易合规与限流红线的规则提醒】
   - 结合小红书最新社区与交易导流风控规则，明确提醒评论区/私信/主页严禁出现的站外导流词、微信号明文/谐音、违禁广告词及刷屏限流雷区，并给出安全自然的评论区承接动作（如统一全包一口价、引导留【雪场+日期+天数】）。
4）【5-10 个面向北美留学生及华人群体的高转化纯雪票选题与严格 ≤20 字标题建议】
   - 给出 6–8 个（5–10 个范围内）可直接拍板成稿的高点击、去广告味纯雪票选题。
   - 每个选题必须包含：目标雪场、痛点切口、**严格 ≤20 字的小红书合规标题（含标点与 Emoji 绝不超过 20 字！）**、两行 9 字内官网红框封面字建议、自然带出主力合作渠道（官方邮件二维码自助取卡机取卡）的软植入方向（不硬喊「低至 5 折」、零内部代号、零住宿酒店词、零「房态」及违禁引流词）。"""

    try:
        res = await call_gemini_with_fallback(
            parts=[{"text": briefing_prompt}],
            system_instruction="你是「北美滑雪研究所」首席增长与合规运营主编（纯雪票专营），擅长结合北美雪场实时动态与小红书最新风控规则制定高转化内容策略。",
            model_chain=cfg["modelChain"],
            api_key=api_key,
            json_mode=False,
            enable_google_search=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"运营简报生成失败: {exc}")

    briefing_item = {
        "id": briefing_id,
        "date": target_date,
        "fetchTime": f"{datetime.now().strftime('%Y-%m-%d %H:%M')} 实时检索简报 ({res['modelUsed']})",
        "summary": f"📊 【每日纯雪票运营与获客简报｜{target_date}】含 Epic 最新雪况与雪票热点、小红书高频搜索词、最新引流限流红线及 5-10 个高转化纯雪票选题",
        "resortsText": res["text"],
    }
    saved = store.upsert_intel(briefing_item)
    await broker.broadcast("intel", "upsert", saved["id"])
    return {
        "skipped": False,
        "modelUsed": res["modelUsed"],
        "briefing": saved,
    }


@app.post("/api/ingest/auto-generate")
async def auto_generate_daily_posts(
    payload: dict[str, Any] = Body(default={}),
    _actor: AuthUser = Depends(require_admin_or_ingest_token),
) -> dict[str, Any]:
    """
    Generate daily Xiaohongshu + Xianyu pure lift-ticket posts directly from the latest real-time snow intel
    AND today's Operations & Acquisition Briefing, enforce compliance, and publish to the workbench.
    """
    store.init_and_seed()
    intel_id = str(payload.get("intelId") or "").strip()
    force = bool(payload.get("force", False))
    xhs_count = max(1, min(4, int(payload.get("xhsCount", 2))))
    xianyu_count = max(0, min(2, int(payload.get("xianyuCount", 1))))

    intel_list = store.list_intel()
    target_intel: dict[str, Any] | None = None
    if isinstance(payload.get("intel"), dict):
        target_intel = payload["intel"]
    elif intel_id:
        target_intel = next((x for x in intel_list if x.get("id") == intel_id), None)
    else:
        target_intel = next((x for x in intel_list if not str(x.get("id", "")).startswith("briefing-")), None)
        if not target_intel and intel_list:
            target_intel = intel_list[0]

    if not target_intel:
        raise HTTPException(status_code=400, detail="情报池暂无可用雪场情报，请先执行一次实时抓取。")

    target_date = str(target_intel.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
    briefing_doc = next((x for x in intel_list if x.get("id") == f"briefing-{target_date}"), None)
    if not briefing_doc:
        briefing_doc = next((x for x in intel_list if str(x.get("id", "")).startswith("briefing-")), None)

    if not force:
        existing_auto = [
            p
            for p in store.list_posts()
            if p.get("date") == target_date and "每日实时雪况自动生成" in str(p.get("sourceBadge") or "")
        ]
        if existing_auto:
            return {
                "skipped": True,
                "reason": f"{target_date} 已自动生成过 {len(existing_auto)} 篇帖子（如需重跑请传 force=true）",
                "date": target_date,
                "createdCount": 0,
                "ids": [p["id"] for p in existing_auto],
                "createdPosts": existing_auto,
            }

    cfg = store.get_config()
    api_key = store.get_gemini_api_key()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="尚未在工作台「⚙️ API配置」中设置 Gemini API Key，无法自动生成帖子（实时雪况情报已成功保存）。",
        )

    anchors = store.list_anchors()
    effective_sys = build_effective_system_prompt(cfg["systemPrompt"], anchors)
    intel_context = (
        f"日期：{target_date}\n"
        f"抓取时间：{target_intel.get('fetchTime', '')}\n"
        f"政策摘要：{target_intel.get('summary', '')}\n"
        f"各雪场实时雪况与开放状态：\n{target_intel.get('resortsText', '')}"
    )
    if briefing_doc:
        intel_context += f"\n\n【当日运营与获客简报（优先从中挑选最高转化纯雪票选题切入）】：\n{briefing_doc.get('resortsText', '')[:4500]}"

    gen_prompt = f"""请基于以下【当日真实采集的北美雪场实时情报与运营获客简报】，自动策划并生成今日可上架高质量【纯雪票】帖子（**已全面停做酒店与酒票打包，全文严禁出现订酒店、酒票套餐或提前7天订房字样**）：
{intel_context}

【任务要求】：
1. 生成 {xhs_count} 篇小红书自取笔记 + {xianyu_count} 篇闲鱼商品文案（不同帖子必须选择不同雪场或不同痛点切入，严禁同质化，全部聚焦纯雪票）：
   - 第 1 篇小红书：优先挑选当日新雪量/雪况最亮眼的雪场（或 Peak Dates 限滑/窗口高价痛点），写「每日雪况」或「政策与票务」，主打**合作旅行社及雪场特惠雪票通道（主力）**叠加少量剩余的官方亲友折扣票名额（低至 5 折，具体以实时报价和余位为准）。
   - 第 2 篇小红书（如需要）：面向北美留学生/华人多人组局、连滑多天或怕踩违规租卡封号坑的痛点，选另一个热门雪场（如 Vail / Whistler Blackcomb / Park City / Heavenly / Breckenridge），写「政策与票务」或「攻略种草」，重点讲透**合作旅行社及雪场特惠雪票通道不受个人季卡名额限制、多人/旺季稳出正规实名雪票**（低至 5 折，具体以实时报价和余位为准）。
   - 闲鱼文案（如需要）：纯雪票高效交易向结构化文案，清晰写明雪场中英文名、主力合作旅行社及雪场特惠雪票通道 + 少量剩余官方亲友票、低至 5 折、具体以实时报价和余位为准、正规实名出票、拍前核价。
2. 【数据真实性铁律】：严禁编造任何未获取的雪况数字或官网票价！如果某雪场字段标注为「未获取」，绝不可编造该字段数值。
3. 【绝对合规红线】：
   - 全文严禁提及酒店预订、酒店打包或酒票套餐！
   - 标题与正文中严禁出现任何内部编号（严禁出现 产品A/B/C/D、A+D、B+C、内部渠道、B渠道 等字样），一律用客户听得懂的大白话！
   - 严禁出现违禁词：保证有房、官方授权、官方合作、最低价、全网第一、私我、私信我、加V、微信、VX、卖票、转账、代购、老铁们、老炮儿、Logo。
   - 每篇正文都必须包含完整免责声明：「具体以实时报价和余位为准」。
   - 小红书文末引导评论区留下【雪场 + 日期 + 天数/人数】，封面采用原生官网票价截图内红框标注风（零官方Logo），并为每篇小红书提供 2 行极简封面红字 `coverNote`（例如 `"旺季窗口价太狠\\n千万别硬买！"`，每行不超过 9 个字）。

请严格返回 JSON 对象：
{{
  "posts": [
    {{
      "platform": "xhs" 或 "xianyu",
      "tier": "P1" 或 "P2",
      "resort": "标准雪场英文名（Vail / Whistler Blackcomb / Park City / Breckenridge / Beaver Creek / Heavenly / Keystone / Northstar / Kirkwood / Stowe）",
      "category": "每日雪况" | "政策与票务" | "攻略种草",
      "product": "仅用于工作台内部筛选标签：B（主力合作渠道雪票） / B+C（合作渠道+少量亲友票） / C（少量亲友票）",
      "coverSuggestion": "原生红框封面建议（无官方Logo）",
      "coverNote": "两行截图内极简红字标注（用\\n换行，如：旺季窗口价太狠\\n千万别硬买！）",
      "title": "吸引点击且合规的纯雪票标题",
      "body": "完整正文与标签"
    }}
  ]
}}"""

    try:
        res = await call_gemini_with_fallback(
            parts=[{"text": gen_prompt}],
            system_instruction=effective_sys,
            model_chain=cfg["modelChain"],
            api_key=api_key,
            json_mode=True,
        )
        parsed = json.loads(res["text"])
        raw_posts = parsed.get("posts") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_posts, list) or not raw_posts:
            raise ValueError("AI 未返回有效的 posts 列表")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 自动生成失败: {exc}")

    created: list[dict[str, Any]] = []
    cover_tasks: list[dict[str, str]] = []
    skipped_noncompliant: list[dict[str, Any]] = []
    compliance_reports: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_posts):
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        body = str(raw.get("body") or "").strip()
        if not title or not body:
            continue

        platform_raw = "xianyu" if raw.get("platform") == "xianyu" else "xhs"
        chk = inspect_text(f"{title}\n{body}", title=title, platform=platform_raw)
        has_hotel = any(k in f"{title}\n{body}" for k in ("房态", "酒店", "酒票", "打包套餐", "提前7天", "提前 7 天"))
        if not chk["ok"] or has_hotel:
            fix_prompt = (
                "以下文案未通过合规、标题20字上限或纯雪票业务质检，请在不改变真实数据的前提下修复全部问题，返回严格 JSON {\"title\": \"...\", \"body\": \"...\"}：\n"
                f"合规详情：{json.dumps(chk, ensure_ascii=False)}；是否误含酒店/套餐内容：{has_hotel}\n"
                "要求：0) 若为小红书(xhs)，标题总字数(含中英文/数字/标点/Emoji)必须严格 ≤ 20 字！"
                "1) 彻底删除任何酒店/打包套餐/提前7天订房内容，只保留合作旅行社及雪场特惠雪票通道+少量亲友票；"
                "2) 清除全部内部代号（A/B/C/D、A+D、B+C、内部渠道）和全部违禁词（含官方合作、官方授权、Logo等）；"
                "3) 确保正文包含「具体以实时报价和余位为准」。\n"
                f"原标题：{title}\n原正文：\n{body}"
            )
            try:
                fix_res = await call_gemini_with_fallback(
                    parts=[{"text": fix_prompt}],
                    system_instruction="你是严格的内容合规修复助手，仅输出合法 JSON。",
                    model_chain=cfg["modelChain"],
                    api_key=api_key,
                    json_mode=True,
                    temperature=0.2,
                )
                fixed = json.loads(fix_res["text"])
                title = str(fixed.get("title") or title).strip()
                body = str(fixed.get("body") or body).strip()
                chk = inspect_text(f"{title}\n{body}", title=title, platform=platform_raw)
                has_hotel = any(k in f"{title}\n{body}" for k in ("房态", "酒店", "酒票", "打包套餐"))
            except Exception:
                pass

        if not chk["ok"] or has_hotel:
            skipped_noncompliant.append({"title": title, "hasHotel": has_hotel, **chk})
            continue

        platform = "xianyu" if raw.get("platform") == "xianyu" else "xhs"
        resort = str(raw.get("resort") or "Vail").strip()
        raw_cat = str(raw.get("category") or "每日雪况").strip()
        category = "政策与票务" if raw_cat == "酒店与套餐" else raw_cat
        raw_prod = str(raw.get("product") or "B+C").strip()
        product = "B+C" if raw_prod in {"A", "D", "A+D", "A+C+D"} else raw_prod
        cover_note = str(raw.get("coverNote") or "旺季窗口价太狠\n千万别硬买！").strip()
        post_obj = {
            "id": f"{platform}-daily-{target_date}-{idx + 1}-{uuid.uuid4().hex[:6]}",
            "platform": platform,
            "date": target_date,
            "pass": "Epic Pass",
            "tier": str(raw.get("tier") or "P1").strip(),
            "resort": resort,
            "category": category,
            "product": product,
            "sourceBadge": f"🤖 生成模型：{res['modelUsed']} (云端自动)",
            "filename": f"{target_date}_{resort}_{category}_{title[:12]}",
            "fetchTime": str(target_intel.get("fetchTime") or datetime.now().strftime("%Y-%m-%d %H:%M")),
            "validity": "7天" if platform == "xianyu" else "48小时",
            "coverSuggestion": str(raw.get("coverSuggestion") or "").strip(),
            "coverImageUrl": "",
            "title": title,
            "body": body,
            "claimedBy": "",
            "claimedByUid": "",
            "claimedAt": "",
            "metrics": {},
        }
        saved = store.upsert_post(post_obj)
        created.append(saved)
        if platform == "xhs":
            cover_tasks.append({"postId": saved["id"], "resort": resort, "coverNote": cover_note})
        compliance_reports.append({"id": saved["id"], "title": title, **chk})

    if created:
        await broker.broadcast("posts", "batch_upsert", ",".join(x["id"] for x in created))

    return {
        "skipped": False,
        "date": target_date,
        "intelId": target_intel.get("id", ""),
        "briefingId": briefing_doc.get("id", "") if briefing_doc else "",
        "modelUsed": res["modelUsed"],
        "createdCount": len(created),
        "ids": [x["id"] for x in created],
        "coverTasks": cover_tasks,
        "complianceSummary": compliance_reports,
        "skippedNonCompliant": skipped_noncompliant,
    }
