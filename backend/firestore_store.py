from __future__ import annotations

import base64
import io
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from google.cloud import firestore
from PIL import Image

from .config import GEMINI_API_KEY
from .seed_data import (
    DEFAULT_MODEL_CHAIN,
    DEFAULT_SYSTEM_PROMPT,
    SEED_ANCHORS,
    SEED_INTEL,
    SEED_POSTS,
    SEED_PRODUCTS,
    SEED_SCRIPTS,
    SEED_SOP,
    SEED_VIRAL,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local_claim_stamp() -> str:
    now = datetime.now()
    return f"{now.month}-{now.day} {now.hour:02d}:{now.minute:02d}"


def _compress_image_for_firestore(binary: bytes, ext: str = ".png") -> tuple[bytes, str, str]:
    """Compress image with Pillow so it stays comfortably under Firestore's 1 MiB document limit."""
    try:
        with Image.open(io.BytesIO(binary)) as img:
            max_side = 1280
            if max(img.width, img.height) > max_side:
                img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            for quality in (84, 72, 58, 45):
                buf = io.BytesIO()
                if has_alpha:
                    img.convert("RGBA").save(buf, format="WEBP", quality=quality, method=4)
                    out_ext = ".webp"
                    mime = "image/webp"
                else:
                    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
                    out_ext = ".jpg"
                    mime = "image/jpeg"
                data = buf.getvalue()
                if len(data) <= 650 * 1024:
                    return data, mime, out_ext

            # Final resize fallback for very dense images
            img.thumbnail((960, 960), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=50, optimize=True)
            return buf.getvalue(), "image/jpeg", ".jpg"
    except Exception:
        if len(binary) > 680 * 1024:
            raise ValueError("图片体积过大，请压缩至 650KB 以内或上传标准 PNG/JPG 图片")
        mime_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }
        return binary, mime_map.get(ext.lower(), "image/png"), ext.lower()


class FirestoreStore:
    """Google Cloud Firestore Enterprise persistence store with atomic claim transactions."""

    mode = "firestore"

    def __init__(self, project_id: str, database_id: str) -> None:
        self.project_id = project_id
        self.database_id = database_id
        self._client: firestore.Client | None = None
        self._seeded = False

    @property
    def db(self) -> firestore.Client:
        if self._client is None:
            self._client = firestore.Client(
                project=self.project_id,
                database=self.database_id,
            )
        return self._client

    def _is_empty(self, collection_name: str) -> bool:
        docs = list(self.db.collection(collection_name).limit(1).stream())
        return len(docs) == 0

    def init_and_seed(self) -> None:
        if self._seeded:
            return
        now = _utc_now()

        if self._is_empty("posts"):
            for p in SEED_POSTS:
                doc = self._normalize_post(p, now)
                self.db.collection("posts").document(doc["id"]).set(doc)

        if self._is_empty("intel"):
            for item in SEED_INTEL:
                doc = {
                    "id": item["id"],
                    "date": item["date"],
                    "fetchTime": item.get("fetchTime", ""),
                    "summary": item.get("summary", ""),
                    "resortsText": item.get("resortsText", ""),
                    "createdAt": now,
                }
                self.db.collection("intel").document(doc["id"]).set(doc)

        if self._is_empty("virals"):
            for v in SEED_VIRAL:
                doc = {
                    "id": v["id"],
                    "date": v["date"],
                    "resort": v.get("resort", ""),
                    "product": v.get("product", ""),
                    "title": v.get("title", ""),
                    "metrics": v.get("metrics") or {},
                    "notes": v.get("notes", ""),
                    "images": v.get("images") or [],
                    "submittedByUid": "seed-admin",
                    "submittedByName": "主理人",
                    "createdAt": now,
                }
                self.db.collection("virals").document(doc["id"]).set(doc)

        if self._is_empty("scripts"):
            for idx, s in enumerate(SEED_SCRIPTS):
                doc = {
                    "id": s["id"],
                    "category": s["category"],
                    "title": s["title"],
                    "content": s["content"],
                    "inSop": bool(s.get("inSop", True)),
                    "sortOrder": idx,
                    "createdAt": now,
                }
                self.db.collection("scripts").document(doc["id"]).set(doc)

        if self._is_empty("sop_modules"):
            for m in SEED_SOP:
                doc = {
                    "id": m["id"],
                    "order": int(m["order"]),
                    "title": m["title"],
                    "content": m["content"],
                    "updatedAt": now,
                }
                self.db.collection("sop_modules").document(doc["id"]).set(doc)

        if self._is_empty("anchors"):
            for a in SEED_ANCHORS:
                doc = {
                    "id": a["id"],
                    "enabled": bool(a.get("enabled", True)),
                    "title": a["title"],
                    "content": a["content"],
                    "createdAt": now,
                }
                self.db.collection("anchors").document(doc["id"]).set(doc)

        cfg_ref = self.db.collection("app_config").document("prompt_kernel")
        if not cfg_ref.get().exists:
            cfg_ref.set(
                {
                    "key": "prompt_kernel",
                    "text": DEFAULT_SYSTEM_PROMPT,
                    "modelChain": DEFAULT_MODEL_CHAIN,
                    "updatedAt": now,
                }
            )

        tok_ref = self.db.collection("app_config").document("ingest_token")
        if not tok_ref.get().exists:
            tok_ref.set(
                {
                    "key": "ingest_token",
                    "token": f"ski_{secrets.token_urlsafe(24)}",
                    "updatedAt": now,
                }
            )

        self._seeded = True

    @staticmethod
    def _normalize_post(p: dict[str, Any], now: str, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        prev = existing or {}
        cover_url = str(p.get("coverImageUrl", prev.get("coverImageUrl", "")) or "").strip()
        raw_gallery = p.get("galleryUrls") if isinstance(p.get("galleryUrls"), list) else prev.get("galleryUrls", [])
        raw_items = p.get("galleryItems") if isinstance(p.get("galleryItems"), list) else prev.get("galleryItems", [])

        norm_items: list[dict[str, str]] = []
        seen_item_urls: set[str] = set()
        for it in (raw_items if isinstance(raw_items, list) else []):
            if isinstance(it, dict) and str(it.get("url") or "").strip():
                u = str(it["url"]).strip()
                if u not in seen_item_urls:
                    seen_item_urls.add(u)
                    norm_items.append(
                        {
                            "url": u,
                            "label": str(it.get("label") or "").strip()[:80],
                            "sourceType": str(it.get("sourceType") or "").strip()[:40],
                        }
                    )

        merged_urls: list[str] = []
        for u in (
            ([cover_url] if cover_url else [])
            + [str(x).strip() for x in (raw_gallery if isinstance(raw_gallery, list) else []) if str(x).strip()]
            + [x["url"] for x in norm_items]
        ):
            if u and u not in merged_urls:
                merged_urls.append(u)

        return {
            "id": p["id"],
            "platform": p.get("platform", prev.get("platform", "xhs")),
            "date": p.get("date", prev.get("date", datetime.now().strftime("%Y-%m-%d"))),
            "pass": p.get("pass", prev.get("pass", "Epic Pass")),
            "tier": p.get("tier", prev.get("tier", "P1")),
            "resort": p.get("resort", prev.get("resort", "Epic")),
            "category": p.get("category", prev.get("category", "政策与票务")),
            "product": p.get("product", prev.get("product", "")),
            "sourceBadge": p.get("sourceBadge", prev.get("sourceBadge", "")),
            "filename": p.get("filename", prev.get("filename", "")),
            "fetchTime": p.get("fetchTime", prev.get("fetchTime", "")),
            "validity": p.get("validity", prev.get("validity", "48小时")),
            "coverSuggestion": p.get("coverSuggestion", prev.get("coverSuggestion", "")),
            "coverImageUrl": cover_url,
            "galleryUrls": merged_urls[:20],
            "galleryItems": norm_items[:20],
            "title": p.get("title", prev.get("title", "")),
            "body": p.get("body", prev.get("body", "")),
            "claimedBy": p.get("claimedBy", prev.get("claimedBy", "")) or "",
            "claimedByUid": p.get("claimedByUid", prev.get("claimedByUid", "")) or "",
            "claimedAt": p.get("claimedAt", prev.get("claimedAt", "")) or "",
            "metrics": p.get("metrics") if isinstance(p.get("metrics"), dict) else prev.get("metrics", {}),
            "createdAt": prev.get("createdAt") or p.get("createdAt") or now,
            "updatedAt": now,
        }

    # -------------------- POSTS --------------------

    def list_posts(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("posts").stream()]
        docs.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("createdAt") or "")), reverse=True)
        return docs

    def get_post(self, post_id: str) -> dict[str, Any] | None:
        snap = self.db.collection("posts").document(post_id).get()
        return snap.to_dict() if snap.exists else None

    def upsert_post(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        post_id = item.get("id") or f"{item.get('platform', 'xhs')}-{uuid.uuid4().hex[:10]}"
        doc_ref = self.db.collection("posts").document(post_id)
        existing_snap = doc_ref.get()
        existing = existing_snap.to_dict() if existing_snap.exists else None
        normalized = self._normalize_post({**item, "id": post_id}, now, existing=existing)
        doc_ref.set(normalized)
        return normalized

    def delete_post(self, post_id: str) -> bool:
        doc_ref = self.db.collection("posts").document(post_id)
        if not doc_ref.get().exists:
            return False
        doc_ref.delete()
        return True

    def claim_post(
        self, post_id: str, agent_name: str, agent_uid: str = ""
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically claim an unclaimed post using a Firestore transaction."""
        doc_ref = self.db.collection("posts").document(post_id)
        clean_agent = agent_name.strip() or "未知代理"
        now_iso = _utc_now()
        stamp = _local_claim_stamp()

        @firestore.transactional
        def _txn_claim(transaction: firestore.Transaction) -> tuple[str, dict[str, Any] | None]:
            snap = doc_ref.get(transaction=transaction)
            if not snap.exists:
                return ("not_found", None)
            data = snap.to_dict() or {}
            if data.get("claimedBy"):
                return ("conflict", data)
            updated = {
                **data,
                "claimedBy": clean_agent,
                "claimedByUid": agent_uid,
                "claimedAt": stamp,
                "updatedAt": now_iso,
            }
            transaction.update(
                doc_ref,
                {
                    "claimedBy": clean_agent,
                    "claimedByUid": agent_uid,
                    "claimedAt": stamp,
                    "updatedAt": now_iso,
                },
            )
            return ("ok", updated)

        txn = self.db.transaction()
        return _txn_claim(txn)

    def release_post(self, post_id: str) -> dict[str, Any] | None:
        doc_ref = self.db.collection("posts").document(post_id)
        snap = doc_ref.get()
        if not snap.exists:
            return None
        now_iso = _utc_now()
        doc_ref.update(
            {
                "claimedBy": "",
                "claimedByUid": "",
                "claimedAt": "",
                "updatedAt": now_iso,
            }
        )
        updated = snap.to_dict() or {}
        updated.update({"claimedBy": "", "claimedByUid": "", "claimedAt": "", "updatedAt": now_iso})
        return updated

    # -------------------- INTEL --------------------

    def list_intel(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("intel").stream()]
        docs.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("createdAt") or "")), reverse=True)
        return docs

    def upsert_intel(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        iid = item.get("id") or f"intel-{uuid.uuid4().hex[:8]}"
        doc = {
            "id": iid,
            "date": item.get("date", datetime.now().strftime("%Y-%m-%d")),
            "fetchTime": item.get("fetchTime", datetime.now().strftime("%Y-%m-%d %H:%M")),
            "summary": item.get("summary", ""),
            "resortsText": item.get("resortsText", ""),
            "createdAt": item.get("createdAt") or now,
        }
        self.db.collection("intel").document(iid).set(doc)
        return doc

    def delete_intel(self, intel_id: str) -> bool:
        ref = self.db.collection("intel").document(intel_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- VIRALS --------------------

    def list_virals(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("virals").stream()]
        docs.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("createdAt") or "")), reverse=True)
        return docs

    def upsert_viral(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        vid = item.get("id") or f"viral-{uuid.uuid4().hex[:8]}"
        doc = {
            "id": vid,
            "date": item.get("date", datetime.now().strftime("%Y-%m-%d")),
            "resort": item.get("resort", "Epic"),
            "product": item.get("product", "C"),
            "title": item.get("title", "未命名复盘"),
            "metrics": item.get("metrics") or {},
            "notes": item.get("notes", ""),
            "images": item.get("images") or [],
            "submittedByUid": item.get("submittedByUid", ""),
            "submittedByName": item.get("submittedByName", ""),
            "createdAt": item.get("createdAt") or now,
        }
        self.db.collection("virals").document(vid).set(doc)
        return doc

    def delete_viral(self, viral_id: str) -> bool:
        ref = self.db.collection("virals").document(viral_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- SCRIPTS --------------------

    def list_scripts(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("scripts").stream()]
        docs.sort(key=lambda x: (int(x.get("sortOrder", 0)), str(x.get("createdAt") or "")))
        return docs

    def upsert_script(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        sid = item.get("id") or f"sc-{uuid.uuid4().hex[:8]}"
        ref = self.db.collection("scripts").document(sid)
        prev = ref.get().to_dict() if ref.get().exists else {}
        doc = {
            "id": sid,
            "category": item.get("category", prev.get("category", "高频异议与FAQ")),
            "title": item["title"],
            "content": item["content"],
            "inSop": bool(item.get("inSop", prev.get("inSop", True))),
            "sortOrder": int(prev.get("sortOrder", int(datetime.now().timestamp()))),
            "createdAt": prev.get("createdAt") or now,
        }
        ref.set(doc)
        return doc

    def toggle_script_star(self, script_id: str, in_sop: bool | None = None) -> dict[str, Any] | None:
        ref = self.db.collection("scripts").document(script_id)
        snap = ref.get()
        if not snap.exists:
            return None
        doc = snap.to_dict() or {}
        new_val = (not bool(doc.get("inSop", False))) if in_sop is None else bool(in_sop)
        ref.update({"inSop": new_val})
        doc["inSop"] = new_val
        return doc

    def delete_script(self, script_id: str) -> bool:
        ref = self.db.collection("scripts").document(script_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- SOP --------------------

    def list_sop(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("sop_modules").stream()]
        docs.sort(key=lambda x: int(x.get("order", 0)))
        return docs

    def update_sop(self, sop_id: str, title: str | None, content: str) -> dict[str, Any] | None:
        ref = self.db.collection("sop_modules").document(sop_id)
        snap = ref.get()
        if not snap.exists:
            return None
        doc = snap.to_dict() or {}
        patch: dict[str, Any] = {"content": content, "updatedAt": _utc_now()}
        if title:
            patch["title"] = title
        ref.update(patch)
        doc.update(patch)
        return doc

    # -------------------- ANCHORS --------------------

    def list_anchors(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("anchors").stream()]
        docs.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
        return docs

    def upsert_anchor(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        aid = item.get("id") or f"anc-{uuid.uuid4().hex[:8]}"
        doc = {
            "id": aid,
            "enabled": bool(item.get("enabled", True)),
            "title": item["title"],
            "content": item["content"],
            "createdAt": item.get("createdAt") or now,
        }
        self.db.collection("anchors").document(aid).set(doc)
        return doc

    def delete_anchor(self, anchor_id: str) -> bool:
        ref = self.db.collection("anchors").document(anchor_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- PRODUCTS --------------------

    def _seed_products_if_empty(self) -> None:
        if not self._is_empty("products"):
            return
        now = _utc_now()
        for idx, pr in enumerate(SEED_PRODUCTS, start=1):
            pid = str(pr.get("id") or f"prod-{idx}")
            code = str(pr["code"])
            doc = {
                "id": pid,
                "code": code,
                "tag": str(pr.get("tag") or code.split("（")[0].strip()),
                "isPrimary": bool(pr.get("isPrimary", idx == 1)),
                "enabled": bool(pr.get("enabled", True)),
                "sortOrder": int(pr.get("sortOrder", idx)),
                "internal": str(pr["internal"]),
                "plain": str(pr["plain"]),
                "createdAt": now,
                "updatedAt": now,
            }
            self.db.collection("products").document(pid).set(doc)

    def list_products(self) -> list[dict[str, Any]]:
        self._seed_products_if_empty()
        docs = [d.to_dict() for d in self.db.collection("products").stream()]
        docs.sort(key=lambda x: (int(x.get("sortOrder", 99)), str(x.get("createdAt") or "")))
        return docs

    def upsert_product(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        pid = str(item.get("id") or "").strip() or f"prod-{uuid.uuid4().hex[:8]}"
        ref = self.db.collection("products").document(pid)
        prev = ref.get().to_dict() if ref.get().exists else {}
        code = str(item.get("code") or prev.get("code") or "未命名产品").strip()
        tag = str(item.get("tag") or prev.get("tag") or code.split("（")[0].split("(")[0].strip()).strip()
        doc = {
            "id": pid,
            "code": code,
            "tag": tag,
            "isPrimary": bool(item.get("isPrimary", prev.get("isPrimary", False))),
            "enabled": bool(item.get("enabled", prev.get("enabled", True))),
            "sortOrder": int(item.get("sortOrder", prev.get("sortOrder", 10))),
            "internal": str(item.get("internal") if "internal" in item else prev.get("internal", "")).strip(),
            "plain": str(item.get("plain") if "plain" in item else prev.get("plain", "")).strip(),
            "createdAt": prev.get("createdAt") or now,
            "updatedAt": now,
        }
        ref.set(doc)
        return doc

    def delete_product(self, product_id: str) -> bool:
        ref = self.db.collection("products").document(product_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- CONFIG & INGEST TOKEN --------------------

    def get_config(self) -> dict[str, Any]:
        snap = self.db.collection("app_config").document("prompt_kernel").get()
        val = snap.to_dict() if snap.exists else {}
        return {
            "systemPrompt": val.get("text") or DEFAULT_SYSTEM_PROMPT,
            "modelChain": val.get("modelChain") or DEFAULT_MODEL_CHAIN,
            "hasApiKey": bool(self.get_gemini_api_key()),
            "storageMode": self.mode,
        }

    def get_gemini_api_key(self) -> str:
        if GEMINI_API_KEY:
            return GEMINI_API_KEY
        snap = self.db.collection("app_config").document("gemini_api_key").get()
        val = snap.to_dict() if snap.exists else {}
        return str(val.get("value") or "").strip()

    def update_config(
        self,
        system_prompt: str | None = None,
        model_chain: list[str] | None = None,
        gemini_api_key: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        current = self.get_config()
        self.db.collection("app_config").document("prompt_kernel").set(
            {
                "key": "prompt_kernel",
                "text": system_prompt if system_prompt is not None else current["systemPrompt"],
                "modelChain": model_chain if model_chain else current["modelChain"],
                "updatedAt": now,
            }
        )
        if gemini_api_key is not None:
            self.db.collection("app_config").document("gemini_api_key").set(
                {
                    "key": "gemini_api_key",
                    "value": gemini_api_key.strip(),
                    "updatedAt": now,
                }
            )
        return self.get_config()

    def get_ingest_token(self) -> str:
        ref = self.db.collection("app_config").document("ingest_token")
        snap = ref.get()
        if snap.exists:
            tok = str((snap.to_dict() or {}).get("token") or "").strip()
            if tok:
                return tok
        new_tok = f"ski_{secrets.token_urlsafe(24)}"
        ref.set({"key": "ingest_token", "token": new_tok, "updatedAt": _utc_now()})
        return new_tok

    def rotate_ingest_token(self) -> str:
        new_tok = f"ski_{secrets.token_urlsafe(24)}"
        self.db.collection("app_config").document("ingest_token").set(
            {"key": "ingest_token", "token": new_tok, "updatedAt": _utc_now()}
        )
        return new_tok

    # -------------------- PERSISTENT IMAGE UPLOADS --------------------

    def save_upload(
        self, binary: bytes, ext: str = ".png", prefix: str = "img", uploaded_by_uid: str = ""
    ) -> dict[str, str]:
        compressed, mime, final_ext = _compress_image_for_firestore(binary, ext)
        filename = f"{prefix}-{uuid.uuid4().hex[:12]}{final_ext}"
        b64 = base64.b64encode(compressed).decode("ascii")
        self.db.collection("uploads").document(filename).set(
            {
                "id": filename,
                "mimeType": mime,
                "dataBase64": b64,
                "sizeBytes": len(compressed),
                "uploadedByUid": uploaded_by_uid,
                "createdAt": _utc_now(),
            }
        )
        return {"url": f"/uploads/{filename}", "filename": filename, "mimeType": mime}

    def get_upload(self, filename: str) -> tuple[bytes, str] | None:
        snap = self.db.collection("uploads").document(filename).get()
        if not snap.exists:
            return None
        doc = snap.to_dict() or {}
        b64 = doc.get("dataBase64")
        if not b64:
            return None
        return base64.b64decode(b64), str(doc.get("mimeType") or "image/png")

    # -------------------- MEDIA ASSET LIBRARY --------------------

    def list_media(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("media_assets").stream()]
        docs.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
        return docs

    def upsert_media(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        mid = str(item.get("id") or "").strip() or f"media-{uuid.uuid4().hex[:10]}"
        ref = self.db.collection("media_assets").document(mid)
        prev = ref.get().to_dict() if ref.get().exists else {}
        doc = {
            "id": mid,
            "resort": str(item.get("resort") or prev.get("resort") or "通用").strip() or "通用",
            "sourceType": str(item.get("sourceType") or prev.get("sourceType") or "own_photo").strip() or "own_photo",
            "title": str(item.get("title") or prev.get("title") or "").strip(),
            "url": str(item.get("url") or prev.get("url") or "").strip(),
            "licenseNote": str(item.get("licenseNote") or prev.get("licenseNote") or "").strip(),
            "uploadedBy": str(item.get("uploadedBy") or prev.get("uploadedBy") or "").strip(),
            "createdAt": prev.get("createdAt") or str(item.get("createdAt") or now),
            "updatedAt": now,
        }
        ref.set(doc)
        return doc

    def delete_media(self, media_id: str) -> bool:
        ref = self.db.collection("media_assets").document(media_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    # -------------------- USERS & ALLOWED AGENTS (RBAC) --------------------

    @staticmethod
    def _email_doc_id(email: str) -> str:
        return email.strip().lower()

    def get_allowed_agent(self, email: str) -> dict[str, Any] | None:
        key = self._email_doc_id(email)
        if not key:
            return None
        snap = self.db.collection("allowed_agents").document(key).get()
        return snap.to_dict() if snap.exists else None

    def list_allowed_agents(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() for d in self.db.collection("allowed_agents").stream()]
        docs.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
        return docs

    def upsert_allowed_agent(
        self, email: str, display_name: str = "", note: str = "", added_by_uid: str = ""
    ) -> dict[str, Any]:
        key = self._email_doc_id(email)
        now = _utc_now()
        ref = self.db.collection("allowed_agents").document(key)
        prev = ref.get().to_dict() if ref.get().exists else {}
        doc = {
            "email": key,
            "displayName": display_name.strip() or prev.get("displayName") or key.split("@")[0],
            "note": note.strip(),
            "addedByUid": prev.get("addedByUid") or added_by_uid,
            "createdAt": prev.get("createdAt") or now,
            "updatedAt": now,
        }
        ref.set(doc)
        return doc

    def delete_allowed_agent(self, email: str) -> bool:
        key = self._email_doc_id(email)
        ref = self.db.collection("allowed_agents").document(key)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    def sync_user_profile(
        self, uid: str, email: str, display_name: str, photo_url: str, role: str
    ) -> dict[str, Any]:
        now = _utc_now()
        pub_ref = self.db.collection("users").document(uid)
        prev_pub = pub_ref.get().to_dict() if pub_ref.get().exists else {}
        final_name = prev_pub.get("displayName") or display_name or email.split("@")[0]
        pub_doc = {
            "uid": uid,
            "displayName": final_name[:100],
            "photoURL": (photo_url or "")[:1024],
            "role": role,
            "createdAt": prev_pub.get("createdAt") or now,
            "updatedAt": now,
        }
        pub_ref.set(pub_doc)
        self.db.collection("users_private").document(uid).set(
            {
                "uid": uid,
                "email": email.strip().lower(),
                "updatedAt": now,
            }
        )
        return {**pub_doc, "email": email.strip().lower()}

    def update_user_display_name(self, uid: str, display_name: str) -> dict[str, Any] | None:
        ref = self.db.collection("users").document(uid)
        snap = ref.get()
        if not snap.exists:
            return None
        clean = display_name.strip()[:100]
        ref.update({"displayName": clean, "updatedAt": _utc_now()})
        doc = snap.to_dict() or {}
        doc["displayName"] = clean
        return doc
