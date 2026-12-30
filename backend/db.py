from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

try:
    import sqlite3
except ImportError:
    sqlite3 = None  # type: ignore[assignment]

import httpx

from .config import (
    DB_PATH,
    FIREBASE_PROJECT_ID,
    FIRESTORE_DATABASE_ID,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    UPLOAD_DIR,
    USE_LOCAL_SQLITE,
)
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


class BaseStore(Protocol):
    mode: str

    def init_and_seed(self) -> None: ...
    def list_posts(self) -> list[dict[str, Any]]: ...
    def get_post(self, post_id: str) -> dict[str, Any] | None: ...
    def upsert_post(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_post(self, post_id: str) -> bool: ...
    def claim_post(
        self, post_id: str, agent_name: str, agent_uid: str = ""
    ) -> tuple[str, dict[str, Any] | None]: ...
    def release_post(self, post_id: str) -> dict[str, Any] | None: ...
    def list_intel(self) -> list[dict[str, Any]]: ...
    def upsert_intel(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_intel(self, intel_id: str) -> bool: ...
    def list_virals(self) -> list[dict[str, Any]]: ...
    def upsert_viral(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_viral(self, viral_id: str) -> bool: ...
    def list_scripts(self) -> list[dict[str, Any]]: ...
    def upsert_script(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def toggle_script_star(self, script_id: str, in_sop: bool | None = None) -> dict[str, Any] | None: ...
    def delete_script(self, script_id: str) -> bool: ...
    def list_sop(self) -> list[dict[str, Any]]: ...
    def update_sop(self, sop_id: str, title: str | None, content: str) -> dict[str, Any] | None: ...
    def list_anchors(self) -> list[dict[str, Any]]: ...
    def upsert_anchor(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_anchor(self, anchor_id: str) -> bool: ...
    def list_products(self) -> list[dict[str, Any]]: ...
    def upsert_product(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_product(self, product_id: str) -> bool: ...
    def list_media(self) -> list[dict[str, Any]]: ...
    def upsert_media(self, item: dict[str, Any]) -> dict[str, Any]: ...
    def delete_media(self, media_id: str) -> bool: ...
    def get_config(self) -> dict[str, Any]: ...
    def update_config(
        self,
        system_prompt: str | None = None,
        model_chain: list[str] | None = None,
        gemini_api_key: str | None = None,
    ) -> dict[str, Any]: ...
    def get_gemini_api_key(self) -> str: ...
    def get_ingest_token(self) -> str: ...
    def rotate_ingest_token(self) -> str: ...
    def save_upload(
        self, binary: bytes, ext: str = ".png", prefix: str = "img", uploaded_by_uid: str = ""
    ) -> dict[str, str]: ...
    def get_upload(self, filename: str) -> tuple[bytes, str] | None: ...
    def get_allowed_agent(self, email: str) -> dict[str, Any] | None: ...
    def list_allowed_agents(self) -> list[dict[str, Any]]: ...
    def upsert_allowed_agent(
        self, email: str, display_name: str = "", note: str = "", added_by_uid: str = ""
    ) -> dict[str, Any]: ...
    def delete_allowed_agent(self, email: str) -> bool: ...
    def sync_user_profile(
        self, uid: str, email: str, display_name: str, photo_url: str, role: str
    ) -> dict[str, Any]: ...
    def update_user_display_name(self, uid: str, display_name: str) -> dict[str, Any] | None: ...


class SQLiteStore:
    """Thread-safe SQLite store with WAL mode and atomic post claiming."""

    mode = "sqlite"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def init_and_seed(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS posts (
                    id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    date TEXT NOT NULL,
                    pass TEXT DEFAULT 'Epic Pass',
                    tier TEXT DEFAULT 'P1',
                    resort TEXT DEFAULT '',
                    category TEXT DEFAULT '',
                    product TEXT DEFAULT '',
                    source_badge TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    fetch_time TEXT DEFAULT '',
                    validity TEXT DEFAULT '',
                    cover_suggestion TEXT DEFAULT '',
                    cover_image_url TEXT DEFAULT '',
                    gallery_json TEXT DEFAULT '[]',
                    gallery_items_json TEXT DEFAULT '[]',
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    claimed_by TEXT DEFAULT '',
                    claimed_at TEXT DEFAULT '',
                    metrics_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS intel (
                    id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    fetch_time TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    resorts_text TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS virals (
                    id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    resort TEXT DEFAULT '',
                    product TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    metrics_json TEXT DEFAULT '{}',
                    notes TEXT DEFAULT '',
                    images_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scripts (
                    id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    in_sop INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sop_modules (
                    id TEXT PRIMARY KEY,
                    module_order INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS anchors (
                    id TEXT PRIMARY KEY,
                    enabled INTEGER DEFAULT 1,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS products (
                    id TEXT PRIMARY KEY,
                    code TEXT NOT NULL,
                    tag TEXT DEFAULT '',
                    is_primary INTEGER DEFAULT 0,
                    enabled INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0,
                    internal TEXT NOT NULL,
                    plain TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS media_assets (
                    id TEXT PRIMARY KEY,
                    resort TEXT DEFAULT '通用',
                    source_type TEXT DEFAULT 'own_photo',
                    title TEXT DEFAULT '',
                    url TEXT NOT NULL,
                    license_note TEXT DEFAULT '',
                    uploaded_by TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_config (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            post_cols = {r["name"] for r in conn.execute("PRAGMA table_info(posts)").fetchall()}
            if "gallery_json" not in post_cols:
                conn.execute("ALTER TABLE posts ADD COLUMN gallery_json TEXT DEFAULT '[]'")
            if "gallery_items_json" not in post_cols:
                conn.execute("ALTER TABLE posts ADD COLUMN gallery_items_json TEXT DEFAULT '[]'")
            prod_count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
            if prod_count == 0:
                now_p = _utc_now()
                for idx, pr in enumerate(SEED_PRODUCTS, start=1):
                    conn.execute(
                        "INSERT OR IGNORE INTO products (id, code, tag, is_primary, enabled, sort_order, internal, plain, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            pr.get("id") or f"prod-{idx}",
                            pr["code"],
                            pr.get("tag") or pr["code"].split("（")[0].strip(),
                            1 if pr.get("isPrimary", idx == 1) else 0,
                            1 if pr.get("enabled", True) else 0,
                            int(pr.get("sortOrder", idx)),
                            pr["internal"],
                            pr["plain"],
                            now_p,
                        ),
                    )
            seeded = conn.execute(
                "SELECT value_json FROM app_config WHERE key='seeded_v1'"
            ).fetchone()
            if not seeded:
                now = _utc_now()
                for idx, p in enumerate(SEED_POSTS):
                    self._insert_post_row(conn, p, now)
                for it in SEED_INTEL:
                    conn.execute(
                        "INSERT OR IGNORE INTO intel (id, date, fetch_time, summary, resorts_text, created_at) VALUES (?,?,?,?,?,?)",
                        (it["id"], it["date"], it.get("fetchTime", ""), it.get("summary", ""), it.get("resortsText", ""), now),
                    )
                for v in SEED_VIRAL:
                    conn.execute(
                        "INSERT OR IGNORE INTO virals (id, date, resort, product, title, metrics_json, notes, images_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            v["id"],
                            v["date"],
                            v.get("resort", ""),
                            v.get("product", ""),
                            v["title"],
                            json.dumps(v.get("metrics", {}), ensure_ascii=False),
                            v.get("notes", ""),
                            json.dumps(v.get("images", []), ensure_ascii=False),
                            now,
                        ),
                    )
                for idx, sc in enumerate(SEED_SCRIPTS):
                    conn.execute(
                        "INSERT OR IGNORE INTO scripts (id, category, title, content, in_sop, sort_order, created_at) VALUES (?,?,?,?,?,?,?)",
                        (sc["id"], sc["category"], sc["title"], sc["content"], 1 if sc.get("inSop", True) else 0, idx, now),
                    )
                for m in SEED_SOP:
                    conn.execute(
                        "INSERT OR IGNORE INTO sop_modules (id, module_order, title, content, updated_at) VALUES (?,?,?,?,?)",
                        (m["id"], m["order"], m["title"], m["content"], now),
                    )
                for a in SEED_ANCHORS:
                    conn.execute(
                        "INSERT OR IGNORE INTO anchors (id, enabled, title, content, created_at) VALUES (?,?,?,?,?)",
                        (a["id"], 1 if a.get("enabled", True) else 0, a["title"], a["content"], now),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO app_config (key, value_json, updated_at) VALUES (?,?,?)",
                    (
                        "prompt_kernel",
                        json.dumps(
                            {"text": DEFAULT_SYSTEM_PROMPT, "modelChain": DEFAULT_MODEL_CHAIN},
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO app_config (key, value_json, updated_at) VALUES ('seeded_v1', 'true', ?)",
                    (now,),
                )
                conn.commit()

    def _insert_post_row(self, conn: sqlite3.Connection, p: dict[str, Any], now: str) -> None:
        prev_row = conn.execute("SELECT cover_image_url, gallery_json, gallery_items_json, created_at FROM posts WHERE id=?", (p["id"],)).fetchone()
        prev_cover = (prev_row["cover_image_url"] or "") if prev_row else ""
        prev_gallery = json.loads(prev_row["gallery_json"] or "[]") if prev_row and prev_row["gallery_json"] else []
        prev_items = json.loads(prev_row["gallery_items_json"] or "[]") if prev_row and prev_row["gallery_items_json"] else []
        created_at = (prev_row["created_at"] or now) if prev_row else now

        cover_url = p["coverImageUrl"] if "coverImageUrl" in p else prev_cover
        raw_gallery = p["galleryUrls"] if isinstance(p.get("galleryUrls"), list) else prev_gallery
        raw_items = p["galleryItems"] if isinstance(p.get("galleryItems"), list) else prev_items

        norm_items: list[dict[str, str]] = []
        seen_item_urls: set[str] = set()
        for it in raw_items:
            if isinstance(it, dict) and str(it.get("url") or "").strip():
                u = str(it["url"]).strip()
                if u not in seen_item_urls:
                    seen_item_urls.add(u)
                    norm_items.append({
                        "url": u,
                        "label": str(it.get("label") or "").strip(),
                        "sourceType": str(it.get("sourceType") or "").strip(),
                    })

        merged_urls: list[str] = []
        for u in ([cover_url] if cover_url else []) + [str(x).strip() for x in raw_gallery if str(x).strip()] + [x["url"] for x in norm_items]:
            if u and u not in merged_urls:
                merged_urls.append(u)

        conn.execute(
            """
            INSERT INTO posts (
                id, platform, date, pass, tier, resort, category, product,
                source_badge, filename, fetch_time, validity, cover_suggestion, cover_image_url,
                gallery_json, gallery_items_json, title, body, claimed_by, claimed_at, metrics_json, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                platform=excluded.platform,
                date=excluded.date,
                pass=excluded.pass,
                tier=excluded.tier,
                resort=excluded.resort,
                category=excluded.category,
                product=excluded.product,
                source_badge=excluded.source_badge,
                filename=excluded.filename,
                fetch_time=excluded.fetch_time,
                validity=excluded.validity,
                cover_suggestion=excluded.cover_suggestion,
                cover_image_url=excluded.cover_image_url,
                gallery_json=excluded.gallery_json,
                gallery_items_json=excluded.gallery_items_json,
                title=excluded.title,
                body=excluded.body,
                claimed_by=excluded.claimed_by,
                claimed_at=excluded.claimed_at,
                metrics_json=excluded.metrics_json,
                updated_at=excluded.updated_at
            """,
            (
                p["id"],
                p.get("platform", "xhs"),
                p.get("date", datetime.now().strftime("%Y-%m-%d")),
                p.get("pass", "Epic Pass"),
                p.get("tier", "P1"),
                p.get("resort", "Epic"),
                p.get("category", "政策与票务"),
                p.get("product", ""),
                p.get("sourceBadge", ""),
                p.get("filename", ""),
                p.get("fetchTime", ""),
                p.get("validity", "48小时"),
                p.get("coverSuggestion", ""),
                cover_url,
                json.dumps(merged_urls, ensure_ascii=False),
                json.dumps(norm_items[:20], ensure_ascii=False),
                p["title"],
                p["body"],
                p.get("claimedBy", ""),
                p.get("claimedAt", ""),
                json.dumps(p.get("metrics") or {}, ensure_ascii=False),
                created_at,
                now,
            ),
        )

    @staticmethod
    def _row_to_post(row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        return {
            "id": row["id"],
            "platform": row["platform"],
            "date": row["date"],
            "pass": row["pass"],
            "tier": row["tier"],
            "resort": row["resort"],
            "category": row["category"],
            "product": row["product"],
            "sourceBadge": row["source_badge"],
            "filename": row["filename"],
            "fetchTime": row["fetch_time"],
            "validity": row["validity"],
            "coverSuggestion": row["cover_suggestion"],
            "coverImageUrl": row["cover_image_url"],
            "galleryUrls": json.loads(row["gallery_json"] or "[]") if "gallery_json" in keys else [],
            "galleryItems": json.loads(row["gallery_items_json"] or "[]") if "gallery_items_json" in keys else [],
            "title": row["title"],
            "body": row["body"],
            "claimedBy": row["claimed_by"] or "",
            "claimedAt": row["claimed_at"] or "",
            "metrics": json.loads(row["metrics_json"] or "{}"),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_posts(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM posts ORDER BY date DESC, created_at DESC"
            ).fetchall()
            return [self._row_to_post(r) for r in rows]

    def get_post(self, post_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            return self._row_to_post(row) if row else None

    def upsert_post(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        post_id = item.get("id") or f"{item.get('platform', 'xhs')}-{uuid.uuid4().hex[:10]}"
        item = {**item, "id": post_id}
        with self._lock, self._connect() as conn:
            self._insert_post_row(conn, item, now)
            conn.commit()
            row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            return self._row_to_post(row)

    def delete_post(self, post_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
            conn.commit()
            return cur.rowcount > 0

    def claim_post(
        self, post_id: str, agent_name: str, agent_uid: str = ""
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically claim an unclaimed post. Returns ('ok'|'conflict'|'not_found', post)."""
        now_iso = _utc_now()
        stamp = _local_claim_stamp()
        clean_agent = agent_name.strip() or "未知代理"
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE posts
                SET claimed_by=?, claimed_at=?, updated_at=?
                WHERE id=? AND (claimed_by IS NULL OR claimed_by = '')
                """,
                (clean_agent, stamp, now_iso, post_id),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            if not row:
                return ("not_found", None)
            post = self._row_to_post(row)
            if cur.rowcount == 0:
                return ("conflict", post)
            return ("ok", post)

    def release_post(self, post_id: str) -> dict[str, Any] | None:
        now_iso = _utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE posts SET claimed_by='', claimed_at='', updated_at=? WHERE id=?",
                (now_iso, post_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            return self._row_to_post(row) if row else None

    def list_intel(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM intel ORDER BY date DESC, created_at DESC").fetchall()
            return [
                {
                    "id": r["id"],
                    "date": r["date"],
                    "fetchTime": r["fetch_time"],
                    "summary": r["summary"],
                    "resortsText": r["resorts_text"],
                }
                for r in rows
            ]

    def upsert_intel(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        iid = item.get("id") or f"intel-{uuid.uuid4().hex[:8]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO intel (id, date, fetch_time, summary, resorts_text, created_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    date=excluded.date,
                    fetch_time=excluded.fetch_time,
                    summary=excluded.summary,
                    resorts_text=excluded.resorts_text
                """,
                (
                    iid,
                    item.get("date", datetime.now().strftime("%Y-%m-%d")),
                    item.get("fetchTime", datetime.now().strftime("%Y-%m-%d %H:%M")),
                    item.get("summary", ""),
                    item.get("resortsText", ""),
                    now,
                ),
            )
            conn.commit()
        return {**item, "id": iid}

    def delete_intel(self, intel_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM intel WHERE id=?", (intel_id,))
            conn.commit()
            return cur.rowcount > 0

    def list_virals(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM virals ORDER BY date DESC, created_at DESC").fetchall()
            return [
                {
                    "id": r["id"],
                    "date": r["date"],
                    "resort": r["resort"],
                    "product": r["product"],
                    "title": r["title"],
                    "metrics": json.loads(r["metrics_json"] or "{}"),
                    "notes": r["notes"],
                    "images": json.loads(r["images_json"] or "[]"),
                }
                for r in rows
            ]

    def upsert_viral(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        vid = item.get("id") or f"viral-{uuid.uuid4().hex[:8]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO virals (id, date, resort, product, title, metrics_json, notes, images_json, created_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    date=excluded.date,
                    resort=excluded.resort,
                    product=excluded.product,
                    title=excluded.title,
                    metrics_json=excluded.metrics_json,
                    notes=excluded.notes,
                    images_json=excluded.images_json
                """,
                (
                    vid,
                    item.get("date", datetime.now().strftime("%Y-%m-%d")),
                    item.get("resort", "Epic"),
                    item.get("product", "C"),
                    item.get("title", "未命名复盘"),
                    json.dumps(item.get("metrics") or {}, ensure_ascii=False),
                    item.get("notes", ""),
                    json.dumps(item.get("images") or [], ensure_ascii=False),
                    now,
                ),
            )
            conn.commit()
        return {**item, "id": vid}

    def delete_viral(self, viral_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM virals WHERE id=?", (viral_id,))
            conn.commit()
            return cur.rowcount > 0

    def list_scripts(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM scripts ORDER BY sort_order ASC, created_at DESC"
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "category": r["category"],
                    "title": r["title"],
                    "content": r["content"],
                    "inSop": bool(r["in_sop"]),
                }
                for r in rows
            ]

    def upsert_script(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        sid = item.get("id") or f"sc-{uuid.uuid4().hex[:8]}"
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT sort_order FROM scripts WHERE id=?", (sid,)).fetchone()
            sort_order = existing["sort_order"] if existing else -int(datetime.now().timestamp())
            conn.execute(
                """
                INSERT INTO scripts (id, category, title, content, in_sop, sort_order, created_at)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    category=excluded.category,
                    title=excluded.title,
                    content=excluded.content,
                    in_sop=excluded.in_sop
                """,
                (
                    sid,
                    item.get("category", "破冰与需求采集"),
                    item["title"],
                    item["content"],
                    1 if item.get("inSop", True) else 0,
                    sort_order,
                    now,
                ),
            )
            conn.commit()
        return {**item, "id": sid}

    def toggle_script_star(self, script_id: str, in_sop: bool | None = None) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM scripts WHERE id=?", (script_id,)).fetchone()
            if not row:
                return None
            new_val = (not bool(row["in_sop"])) if in_sop is None else bool(in_sop)
            conn.execute("UPDATE scripts SET in_sop=? WHERE id=?", (1 if new_val else 0, script_id))
            conn.commit()
            return {
                "id": row["id"],
                "category": row["category"],
                "title": row["title"],
                "content": row["content"],
                "inSop": new_val,
            }

    def delete_script(self, script_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM scripts WHERE id=?", (script_id,))
            conn.commit()
            return cur.rowcount > 0

    def list_sop(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM sop_modules ORDER BY module_order ASC").fetchall()
            return [
                {
                    "id": r["id"],
                    "order": r["module_order"],
                    "title": r["title"],
                    "content": r["content"],
                }
                for r in rows
            ]

    def update_sop(self, sop_id: str, title: str | None, content: str) -> dict[str, Any] | None:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM sop_modules WHERE id=?", (sop_id,)).fetchone()
            if not row:
                return None
            new_title = title.strip() if title else row["title"]
            conn.execute(
                "UPDATE sop_modules SET title=?, content=?, updated_at=? WHERE id=?",
                (new_title, content, now, sop_id),
            )
            conn.commit()
            return {
                "id": sop_id,
                "order": row["module_order"],
                "title": new_title,
                "content": content,
            }

    def list_anchors(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM anchors ORDER BY created_at DESC").fetchall()
            return [
                {
                    "id": r["id"],
                    "enabled": bool(r["enabled"]),
                    "title": r["title"],
                    "content": r["content"],
                }
                for r in rows
            ]

    def upsert_anchor(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        aid = item.get("id") or f"anc-{uuid.uuid4().hex[:8]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO anchors (id, enabled, title, content, created_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled=excluded.enabled,
                    title=excluded.title,
                    content=excluded.content
                """,
                (aid, 1 if item.get("enabled", True) else 0, item["title"], item["content"], now),
            )
            conn.commit()
        return {**item, "id": aid}

    def delete_anchor(self, anchor_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM anchors WHERE id=?", (anchor_id,))
            conn.commit()
            return cur.rowcount > 0

    def list_products(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM products ORDER BY sort_order ASC, updated_at ASC"
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "code": r["code"],
                    "tag": r["tag"] or r["code"].split("（")[0].strip(),
                    "isPrimary": bool(r["is_primary"]),
                    "enabled": bool(r["enabled"]),
                    "sortOrder": int(r["sort_order"] or 0),
                    "internal": r["internal"],
                    "plain": r["plain"],
                }
                for r in rows
            ]

    def upsert_product(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        pid = str(item.get("id") or "").strip() or f"prod-{uuid.uuid4().hex[:8]}"
        code = str(item.get("code") or "").strip() or "未命名产品"
        tag = str(item.get("tag") or "").strip() or code.split("（")[0].split("(")[0].strip()
        is_primary = bool(item.get("isPrimary", False))
        enabled = bool(item.get("enabled", True))
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT sort_order FROM products WHERE id=?", (pid,)).fetchone()
            default_order = existing["sort_order"] if existing else int(datetime.now().timestamp())
            sort_order = int(item.get("sortOrder", default_order))
            conn.execute(
                """
                INSERT INTO products (id, code, tag, is_primary, enabled, sort_order, internal, plain, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    code=excluded.code,
                    tag=excluded.tag,
                    is_primary=excluded.is_primary,
                    enabled=excluded.enabled,
                    sort_order=excluded.sort_order,
                    internal=excluded.internal,
                    plain=excluded.plain,
                    updated_at=excluded.updated_at
                """,
                (
                    pid,
                    code,
                    tag,
                    1 if is_primary else 0,
                    1 if enabled else 0,
                    sort_order,
                    str(item.get("internal") or "").strip(),
                    str(item.get("plain") or "").strip(),
                    now,
                ),
            )
            conn.commit()
        return {
            "id": pid,
            "code": code,
            "tag": tag,
            "isPrimary": is_primary,
            "enabled": enabled,
            "sortOrder": sort_order,
            "internal": str(item.get("internal") or "").strip(),
            "plain": str(item.get("plain") or "").strip(),
        }

    def delete_product(self, product_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM products WHERE id=?", (product_id,))
            conn.commit()
            return cur.rowcount > 0

    def list_media(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM media_assets ORDER BY created_at DESC"
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "resort": r["resort"] or "通用",
                    "sourceType": r["source_type"] or "own_photo",
                    "title": r["title"] or "",
                    "url": r["url"],
                    "licenseNote": r["license_note"] or "",
                    "uploadedBy": r["uploaded_by"] or "",
                    "createdAt": r["created_at"],
                }
                for r in rows
            ]

    def upsert_media(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        mid = str(item.get("id") or "").strip() or f"media-{uuid.uuid4().hex[:10]}"
        doc = {
            "id": mid,
            "resort": str(item.get("resort") or "通用").strip() or "通用",
            "sourceType": str(item.get("sourceType") or "own_photo").strip() or "own_photo",
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "licenseNote": str(item.get("licenseNote") or "").strip(),
            "uploadedBy": str(item.get("uploadedBy") or "").strip(),
            "createdAt": str(item.get("createdAt") or now),
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO media_assets (id, resort, source_type, title, url, license_note, uploaded_by, created_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    resort=excluded.resort,
                    source_type=excluded.source_type,
                    title=excluded.title,
                    url=excluded.url,
                    license_note=excluded.license_note
                """,
                (
                    doc["id"],
                    doc["resort"],
                    doc["sourceType"],
                    doc["title"],
                    doc["url"],
                    doc["licenseNote"],
                    doc["uploadedBy"],
                    doc["createdAt"],
                ),
            )
            conn.commit()
        return doc

    def delete_media(self, media_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM media_assets WHERE id=?", (media_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_config(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_config WHERE key='prompt_kernel'"
            ).fetchone()
            data = json.loads(row["value_json"]) if row else {}
            return {
                "systemPrompt": data.get("text") or DEFAULT_SYSTEM_PROMPT,
                "modelChain": data.get("modelChain") or DEFAULT_MODEL_CHAIN,
                "hasApiKey": bool(self._resolve_api_key(conn)),
                "storageMode": self.mode,
            }

    def _resolve_api_key(self, conn: sqlite3.Connection) -> str:
        from .config import GEMINI_API_KEY

        if GEMINI_API_KEY:
            return GEMINI_API_KEY
        row = conn.execute(
            "SELECT value_json FROM app_config WHERE key='gemini_api_key'"
        ).fetchone()
        if row:
            try:
                return str(json.loads(row["value_json"]) or "").strip()
            except Exception:
                return ""
        return ""

    def get_gemini_api_key(self) -> str:
        with self._lock, self._connect() as conn:
            return self._resolve_api_key(conn)

    def update_config(
        self,
        system_prompt: str | None = None,
        model_chain: list[str] | None = None,
        gemini_api_key: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_config WHERE key='prompt_kernel'"
            ).fetchone()
            current = json.loads(row["value_json"]) if row else {
                "text": DEFAULT_SYSTEM_PROMPT,
                "modelChain": DEFAULT_MODEL_CHAIN,
            }
            if system_prompt is not None:
                current["text"] = system_prompt
            if model_chain is not None and len(model_chain) >= 1:
                current["modelChain"] = model_chain
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value_json, updated_at) VALUES ('prompt_kernel', ?, ?)",
                (json.dumps(current, ensure_ascii=False), now),
            )
            if gemini_api_key is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO app_config (key, value_json, updated_at) VALUES ('gemini_api_key', ?, ?)",
                    (json.dumps(gemini_api_key.strip()), now),
                )
            conn.commit()
        return self.get_config()

    def get_ingest_token(self) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_config WHERE key='ingest_token'"
            ).fetchone()
            if row:
                try:
                    tok = str(json.loads(row["value_json"]) or "").strip()
                    if tok:
                        return tok
                except Exception:
                    pass
            tok = f"ski_{uuid.uuid4().hex}"
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value_json, updated_at) VALUES ('ingest_token', ?, ?)",
                (json.dumps(tok), _utc_now()),
            )
            conn.commit()
            return tok

    def rotate_ingest_token(self) -> str:
        tok = f"ski_{uuid.uuid4().hex}"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value_json, updated_at) VALUES ('ingest_token', ?, ?)",
                (json.dumps(tok), _utc_now()),
            )
            conn.commit()
        return tok

    def save_upload(
        self, binary: bytes, ext: str = ".png", prefix: str = "img", uploaded_by_uid: str = ""
    ) -> dict[str, str]:
        import mimetypes

        clean_ext = ext if ext.startswith(".") else f".{ext}"
        filename = f"{prefix}-{uuid.uuid4().hex[:12]}{clean_ext.lower()}"
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / filename).write_bytes(binary)
        mime, _ = mimetypes.guess_type(filename)
        return {"url": f"/uploads/{filename}", "filename": filename, "mimeType": mime or "image/jpeg"}

    def get_upload(self, filename: str) -> tuple[bytes, str] | None:
        import mimetypes

        path = UPLOAD_DIR / filename
        if not path.exists() or not path.is_file():
            return None
        mime, _ = mimetypes.guess_type(str(path))
        return path.read_bytes(), (mime or "image/jpeg")

    def get_allowed_agent(self, email: str) -> dict[str, Any] | None:
        return None

    def list_allowed_agents(self) -> list[dict[str, Any]]:
        return []

    def upsert_allowed_agent(
        self, email: str, display_name: str = "", note: str = "", added_by_uid: str = ""
    ) -> dict[str, Any]:
        return {"email": email.strip().lower(), "displayName": display_name, "note": note}

    def delete_allowed_agent(self, email: str) -> bool:
        return False

    def sync_user_profile(
        self, uid: str, email: str, display_name: str, photo_url: str, role: str
    ) -> dict[str, Any]:
        return {"uid": uid, "email": email, "displayName": display_name, "photoURL": photo_url, "role": role}

    def update_user_display_name(self, uid: str, display_name: str) -> dict[str, Any] | None:
        return {"uid": uid, "displayName": display_name}


class SupabaseStore:
    """Supabase PostgREST adapter for one-click cloud deployment (same interface as SQLiteStore)."""

    mode = "supabase"

    def __init__(self, url: str, service_key: str) -> None:
        self.base_url = f"{url}/rest/v1"
        self.headers = {
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {**self.headers, **kwargs.pop("headers", {})}
        with httpx.Client(timeout=15.0) as client:
            resp = client.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
            resp.raise_for_status()
            if resp.text:
                return resp.json()
            return None

    def init_and_seed(self) -> None:
        seeded = self._req("GET", "/app_config?key=eq.seeded_v1&select=key")
        if seeded:
            return
        now = _utc_now()
        for p in SEED_POSTS:
            self.upsert_post(p)
        for it in SEED_INTEL:
            self.upsert_intel(it)
        for v in SEED_VIRAL:
            self.upsert_viral(v)
        for idx, sc in enumerate(SEED_SCRIPTS):
            self.upsert_script({**sc, "sortOrder": idx})
        for m in SEED_SOP:
            self._req(
                "POST",
                "/sop_modules?on_conflict=id",
                headers={"Prefer": "resolution=merge-duplicates,return=representation"},
                json={"id": m["id"], "module_order": m["order"], "title": m["title"], "content": m["content"], "updated_at": now},
            )
        for a in SEED_ANCHORS:
            self.upsert_anchor(a)
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={
                "key": "prompt_kernel",
                "value_json": {"text": DEFAULT_SYSTEM_PROMPT, "modelChain": DEFAULT_MODEL_CHAIN},
                "updated_at": now,
            },
        )
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "seeded_v1", "value_json": True, "updated_at": now},
        )

    @staticmethod
    def _map_post(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "platform": r["platform"],
            "date": r["date"],
            "pass": r.get("pass", "Epic Pass"),
            "tier": r.get("tier", "P1"),
            "resort": r.get("resort", ""),
            "category": r.get("category", ""),
            "product": r.get("product", ""),
            "sourceBadge": r.get("source_badge", ""),
            "filename": r.get("filename", ""),
            "fetchTime": r.get("fetch_time", ""),
            "validity": r.get("validity", ""),
            "coverSuggestion": r.get("cover_suggestion", ""),
            "coverImageUrl": r.get("cover_image_url", ""),
            "title": r["title"],
            "body": r["body"],
            "claimedBy": r.get("claimed_by") or "",
            "claimedAt": r.get("claimed_at") or "",
            "metrics": r.get("metrics_json") or {},
        }

    def list_posts(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/posts?order=date.desc,created_at.desc")
        return [self._map_post(r) for r in rows]

    def get_post(self, post_id: str) -> dict[str, Any] | None:
        rows = self._req("GET", f"/posts?id=eq.{post_id}")
        return self._map_post(rows[0]) if rows else None

    def upsert_post(self, item: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        post_id = item.get("id") or f"{item.get('platform', 'xhs')}-{uuid.uuid4().hex[:10]}"
        payload = {
            "id": post_id,
            "platform": item.get("platform", "xhs"),
            "date": item.get("date", datetime.now().strftime("%Y-%m-%d")),
            "pass": item.get("pass", "Epic Pass"),
            "tier": item.get("tier", "P1"),
            "resort": item.get("resort", "Epic"),
            "category": item.get("category", "政策与票务"),
            "product": item.get("product", ""),
            "source_badge": item.get("sourceBadge", ""),
            "filename": item.get("filename", ""),
            "fetch_time": item.get("fetchTime", ""),
            "validity": item.get("validity", "48小时"),
            "cover_suggestion": item.get("coverSuggestion", ""),
            "cover_image_url": item.get("coverImageUrl", ""),
            "title": item["title"],
            "body": item["body"],
            "claimed_by": item.get("claimedBy", ""),
            "claimed_at": item.get("claimedAt", ""),
            "metrics_json": item.get("metrics") or {},
            "updated_at": now,
        }
        rows = self._req(
            "POST",
            "/posts?on_conflict=id",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json=payload,
        )
        return self._map_post(rows[0])

    def delete_post(self, post_id: str) -> bool:
        rows = self._req("DELETE", f"/posts?id=eq.{post_id}")
        return bool(rows)

    def claim_post(self, post_id: str, agent_name: str) -> tuple[str, dict[str, Any] | None]:
        stamp = _local_claim_stamp()
        clean_agent = agent_name.strip() or "未知代理"
        # Atomic conditional PATCH via PostgREST filter (claimed_by is null or empty)
        rows = self._req(
            "PATCH",
            f"/posts?id=eq.{post_id}&or=(claimed_by.is.null,claimed_by.eq.)",
            json={"claimed_by": clean_agent, "claimed_at": stamp, "updated_at": _utc_now()},
        )
        if rows:
            return ("ok", self._map_post(rows[0]))
        existing = self.get_post(post_id)
        if not existing:
            return ("not_found", None)
        return ("conflict", existing)

    def release_post(self, post_id: str) -> dict[str, Any] | None:
        rows = self._req(
            "PATCH",
            f"/posts?id=eq.{post_id}",
            json={"claimed_by": "", "claimed_at": "", "updated_at": _utc_now()},
        )
        return self._map_post(rows[0]) if rows else None

    def list_intel(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/intel?order=date.desc")
        return [{"id": r["id"], "date": r["date"], "fetchTime": r.get("fetch_time", ""), "summary": r.get("summary", ""), "resortsText": r.get("resorts_text", "")} for r in rows]

    def upsert_intel(self, item: dict[str, Any]) -> dict[str, Any]:
        iid = item.get("id") or f"intel-{uuid.uuid4().hex[:8]}"
        self._req(
            "POST",
            "/intel?on_conflict=id",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"id": iid, "date": item.get("date", datetime.now().strftime("%Y-%m-%d")), "fetch_time": item.get("fetchTime", ""), "summary": item.get("summary", ""), "resorts_text": item.get("resortsText", "")},
        )
        return {**item, "id": iid}

    def delete_intel(self, intel_id: str) -> bool:
        return bool(self._req("DELETE", f"/intel?id=eq.{intel_id}"))

    def list_virals(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/virals?order=date.desc")
        return [{"id": r["id"], "date": r["date"], "resort": r.get("resort", ""), "product": r.get("product", ""), "title": r["title"], "metrics": r.get("metrics_json") or {}, "notes": r.get("notes", ""), "images": r.get("images_json") or []} for r in rows]

    def upsert_viral(self, item: dict[str, Any]) -> dict[str, Any]:
        vid = item.get("id") or f"viral-{uuid.uuid4().hex[:8]}"
        self._req(
            "POST",
            "/virals?on_conflict=id",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"id": vid, "date": item.get("date", datetime.now().strftime("%Y-%m-%d")), "resort": item.get("resort", "Epic"), "product": item.get("product", "C"), "title": item.get("title", "未命名复盘"), "metrics_json": item.get("metrics") or {}, "notes": item.get("notes", ""), "images_json": item.get("images") or []},
        )
        return {**item, "id": vid}

    def delete_viral(self, viral_id: str) -> bool:
        return bool(self._req("DELETE", f"/virals?id=eq.{viral_id}"))

    def list_scripts(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/scripts?order=sort_order.asc")
        return [{"id": r["id"], "category": r["category"], "title": r["title"], "content": r["content"], "inSop": bool(r.get("in_sop", True))} for r in rows]

    def upsert_script(self, item: dict[str, Any]) -> dict[str, Any]:
        sid = item.get("id") or f"sc-{uuid.uuid4().hex[:8]}"
        self._req(
            "POST",
            "/scripts?on_conflict=id",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"id": sid, "category": item.get("category", "破冰与需求采集"), "title": item["title"], "content": item["content"], "in_sop": bool(item.get("inSop", True)), "sort_order": item.get("sortOrder", 0)},
        )
        return {**item, "id": sid}

    def toggle_script_star(self, script_id: str, in_sop: bool | None = None) -> dict[str, Any] | None:
        rows = self._req("GET", f"/scripts?id=eq.{script_id}")
        if not rows:
            return None
        new_val = (not bool(rows[0].get("in_sop"))) if in_sop is None else bool(in_sop)
        updated = self._req("PATCH", f"/scripts?id=eq.{script_id}", json={"in_sop": new_val})
        r = updated[0]
        return {"id": r["id"], "category": r["category"], "title": r["title"], "content": r["content"], "inSop": bool(r["in_sop"])}

    def delete_script(self, script_id: str) -> bool:
        return bool(self._req("DELETE", f"/scripts?id=eq.{script_id}"))

    def list_sop(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/sop_modules?order=module_order.asc")
        return [{"id": r["id"], "order": r["module_order"], "title": r["title"], "content": r["content"]} for r in rows]

    def update_sop(self, sop_id: str, title: str | None, content: str) -> dict[str, Any] | None:
        patch: dict[str, Any] = {"content": content, "updated_at": _utc_now()}
        if title:
            patch["title"] = title
        rows = self._req("PATCH", f"/sop_modules?id=eq.{sop_id}", json=patch)
        if not rows:
            return None
        r = rows[0]
        return {"id": r["id"], "order": r["module_order"], "title": r["title"], "content": r["content"]}

    def list_anchors(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/anchors?order=created_at.desc")
        return [{"id": r["id"], "enabled": bool(r.get("enabled", True)), "title": r["title"], "content": r["content"]} for r in rows]

    def upsert_anchor(self, item: dict[str, Any]) -> dict[str, Any]:
        aid = item.get("id") or f"anc-{uuid.uuid4().hex[:8]}"
        self._req(
            "POST",
            "/anchors?on_conflict=id",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"id": aid, "enabled": bool(item.get("enabled", True)), "title": item["title"], "content": item["content"]},
        )
        return {**item, "id": aid}

    def delete_anchor(self, anchor_id: str) -> bool:
        return bool(self._req("DELETE", f"/anchors?id=eq.{anchor_id}"))

    def list_products(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/app_config?key=eq.products_catalog")
        val = (rows[0].get("value_json") if rows else None)
        if isinstance(val, list) and val:
            return val
        return [dict(p) for p in SEED_PRODUCTS]

    def upsert_product(self, item: dict[str, Any]) -> dict[str, Any]:
        items = self.list_products()
        pid = str(item.get("id") or "").strip() or f"prod-{uuid.uuid4().hex[:8]}"
        code = str(item.get("code") or "").strip() or "未命名产品"
        tag = str(item.get("tag") or "").strip() or code.split("（")[0].split("(")[0].strip()
        saved = {
            "id": pid,
            "code": code,
            "tag": tag,
            "isPrimary": bool(item.get("isPrimary", False)),
            "enabled": bool(item.get("enabled", True)),
            "sortOrder": int(item.get("sortOrder", len(items) + 1)),
            "internal": str(item.get("internal") or "").strip(),
            "plain": str(item.get("plain") or "").strip(),
        }
        replaced = False
        for i, x in enumerate(items):
            if x.get("id") == pid:
                items[i] = saved
                replaced = True
                break
        if not replaced:
            items.append(saved)
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "products_catalog", "value_json": items, "updated_at": _utc_now()},
        )
        return saved

    def delete_product(self, product_id: str) -> bool:
        items = self.list_products()
        new_items = [x for x in items if x.get("id") != product_id]
        if len(new_items) == len(items):
            return False
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "products_catalog", "value_json": new_items, "updated_at": _utc_now()},
        )
        return True

    def list_media(self) -> list[dict[str, Any]]:
        rows = self._req("GET", "/app_config?key=eq.media_library")
        val = (rows[0].get("value_json") if rows else None)
        return val if isinstance(val, list) else []

    def upsert_media(self, item: dict[str, Any]) -> dict[str, Any]:
        items = self.list_media()
        mid = str(item.get("id") or "").strip() or f"media-{uuid.uuid4().hex[:10]}"
        doc = {
            "id": mid,
            "resort": str(item.get("resort") or "通用").strip() or "通用",
            "sourceType": str(item.get("sourceType") or "own_photo").strip() or "own_photo",
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "licenseNote": str(item.get("licenseNote") or "").strip(),
            "uploadedBy": str(item.get("uploadedBy") or "").strip(),
            "createdAt": str(item.get("createdAt") or _utc_now()),
        }
        items = [doc] + [x for x in items if x.get("id") != mid]
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "media_library", "value_json": items, "updated_at": _utc_now()},
        )
        return doc

    def delete_media(self, media_id: str) -> bool:
        items = self.list_media()
        new_items = [x for x in items if x.get("id") != media_id]
        if len(new_items) == len(items):
            return False
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "media_library", "value_json": new_items, "updated_at": _utc_now()},
        )
        return True

    def get_config(self) -> dict[str, Any]:
        rows = self._req("GET", "/app_config?key=eq.prompt_kernel")
        val = (rows[0].get("value_json") if rows else {}) or {}
        return {
            "systemPrompt": val.get("text") or DEFAULT_SYSTEM_PROMPT,
            "modelChain": val.get("modelChain") or DEFAULT_MODEL_CHAIN,
            "hasApiKey": bool(self.get_gemini_api_key()),
            "storageMode": self.mode,
        }

    def get_gemini_api_key(self) -> str:
        from .config import GEMINI_API_KEY

        if GEMINI_API_KEY:
            return GEMINI_API_KEY
        rows = self._req("GET", "/app_config?key=eq.gemini_api_key")
        return str((rows[0].get("value_json") if rows else "") or "").strip()

    def update_config(
        self,
        system_prompt: str | None = None,
        model_chain: list[str] | None = None,
        gemini_api_key: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        current = self.get_config()
        new_kernel = {
            "text": system_prompt if system_prompt is not None else current["systemPrompt"],
            "modelChain": model_chain if model_chain else current["modelChain"],
        }
        self._req(
            "POST",
            "/app_config?on_conflict=key",
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"key": "prompt_kernel", "value_json": new_kernel, "updated_at": now},
        )
        if gemini_api_key is not None:
            self._req(
                "POST",
                "/app_config?on_conflict=key",
                headers={"Prefer": "resolution=merge-duplicates,return=representation"},
                json={"key": "gemini_api_key", "value_json": gemini_api_key.strip(), "updated_at": now},
            )
        return self.get_config()


def create_store() -> BaseStore:
    if FIREBASE_PROJECT_ID and FIRESTORE_DATABASE_ID and not USE_LOCAL_SQLITE:
        from .firestore_store import FirestoreStore

        return FirestoreStore(FIREBASE_PROJECT_ID, FIRESTORE_DATABASE_ID)
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        return SupabaseStore(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    return SQLiteStore(DB_PATH)


store: BaseStore = create_store()
