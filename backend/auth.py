from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Header, HTTPException, Query

try:
    import firebase_admin
    from firebase_admin import auth as fb_auth
except ImportError:  # pragma: no cover - optional when AUTH_DISABLED=1 locally
    firebase_admin = None  # type: ignore[assignment]
    fb_auth = None  # type: ignore[assignment]

from .config import ADMIN_EMAIL, AUTH_DISABLED, FIREBASE_PROJECT_ID
from .db import store

_fb_initialized = False


def _ensure_firebase_app() -> None:
    global _fb_initialized
    if _fb_initialized:
        return
    if firebase_admin is None:
        raise RuntimeError("firebase-admin package is not installed")
    if not firebase_admin._apps:
        opts = {"projectId": FIREBASE_PROJECT_ID} if FIREBASE_PROJECT_ID else None
        firebase_admin.initialize_app(options=opts)
    _fb_initialized = True


@dataclass
class AuthUser:
    uid: str
    email: str
    display_name: str
    photo_url: str
    role: str  # "admin" | "agent" | "pending"

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "email": self.email,
            "displayName": self.display_name,
            "photoURL": self.photo_url,
            "role": self.role,
            "isAdmin": self.role == "admin",
        }


def is_auth_enabled() -> bool:
    return bool(FIREBASE_PROJECT_ID) and not AUTH_DISABLED


def verify_firebase_token(id_token: str) -> AuthUser:
    if not id_token:
        raise HTTPException(status_code=401, detail="请先使用 Google 账号登录")
    try:
        _ensure_firebase_app()
        decoded = fb_auth.verify_id_token(id_token, check_revoked=False)
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"登录凭证无效或已过期，请重新登录 ({exc})")

    uid = str(decoded.get("uid") or decoded.get("sub") or "").strip()
    email = str(decoded.get("email") or "").strip().lower()
    email_verified = bool(decoded.get("email_verified", False))
    google_name = str(decoded.get("name") or "").strip()
    photo_url = str(decoded.get("picture") or "").strip()

    if not uid or not email:
        raise HTTPException(status_code=401, detail="Google 账号信息不完整")

    if email_verified and email == ADMIN_EMAIL:
        role = "admin"
        default_name = google_name or "主理人"
    elif email_verified:
        allowed = store.get_allowed_agent(email)
        if allowed:
            role = "agent"
            default_name = str(allowed.get("displayName") or google_name or email.split("@")[0])
        else:
            role = "pending"
            default_name = google_name or email.split("@")[0]
    else:
        role = "pending"
        default_name = google_name or email.split("@")[0]

    profile = store.sync_user_profile(
        uid=uid,
        email=email,
        display_name=default_name,
        photo_url=photo_url,
        role=role,
    )
    return AuthUser(
        uid=uid,
        email=email,
        display_name=str(profile.get("displayName") or default_name),
        photo_url=photo_url,
        role=role,
    )


def _extract_bearer(authorization: str | None) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


def get_current_user(
    authorization: str | None = Header(default=None),
    x_ingest_token: str | None = Header(default=None, alias="X-Ingest-Token"),
    token: str | None = Query(default=None),
) -> AuthUser:
    if not is_auth_enabled():
        return AuthUser(
            uid="local-admin",
            email=ADMIN_EMAIL,
            display_name="主理人",
            photo_url="",
            role="admin",
        )
    if x_ingest_token:
        expected = store.get_ingest_token()
        if expected and x_ingest_token.strip() == expected:
            return AuthUser(
                uid="ingest-bot",
                email=ADMIN_EMAIL,
                display_name="自动入库脚本",
                photo_url="",
                role="admin",
            )
        raise HTTPException(status_code=401, detail="X-Ingest-Token 无效")
    raw_token = _extract_bearer(authorization) or (token or "").strip()
    return verify_firebase_token(raw_token)


def require_member(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if user.role not in {"admin", "agent"}:
        raise HTTPException(
            status_code=403,
            detail="你的 Google 账号尚未加入代理白名单，请将邮箱发给主理人开通权限。",
        )
    return user


def require_admin(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅主理人可执行此操作")
    return user


def require_admin_or_ingest_token(
    authorization: str | None = Header(default=None),
    x_ingest_token: str | None = Header(default=None, alias="X-Ingest-Token"),
) -> AuthUser:
    if not is_auth_enabled():
        return AuthUser(
            uid="local-admin",
            email=ADMIN_EMAIL,
            display_name="主理人",
            photo_url="",
            role="admin",
        )
    if x_ingest_token:
        expected = store.get_ingest_token()
        if expected and x_ingest_token.strip() == expected:
            return AuthUser(
                uid="ingest-bot",
                email=ADMIN_EMAIL,
                display_name="自动入库脚本",
                photo_url="",
                role="admin",
            )
        raise HTTPException(status_code=401, detail="X-Ingest-Token 无效")
    raw_token = _extract_bearer(authorization)
    user = verify_firebase_token(raw_token)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅主理人或授权脚本可批量推送内容")
    return user
