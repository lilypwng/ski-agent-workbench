from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
WEB_DIR = BASE_DIR / "web"
ASSETS_DIR = BASE_DIR / "assets"
FIREBASE_CONFIG_PATH = BASE_DIR / "firebase-applet-config.json"


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from .env without external dependencies."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _load_firebase_config() -> dict[str, Any]:
    if not FIREBASE_CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(FIREBASE_CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_load_dotenv(BASE_DIR / ".env")
FIREBASE_CLIENT_CONFIG: dict[str, Any] = _load_firebase_config()

try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

DB_PATH = Path(os.environ.get("DB_PATH", str(DATA_DIR / "workbench.db")))
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

FIREBASE_PROJECT_ID = (
    os.environ.get("FIREBASE_PROJECT_ID", "").strip()
    or str(FIREBASE_CLIENT_CONFIG.get("projectId") or "").strip()
)
FIRESTORE_DATABASE_ID = (
    os.environ.get("FIRESTORE_DATABASE_ID", "").strip()
    or str(FIREBASE_CLIENT_CONFIG.get("firestoreDatabaseId") or "").strip()
)
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "lily666peng@gmail.com").strip().lower()
USE_LOCAL_SQLITE = os.environ.get("USE_LOCAL_SQLITE", "").strip().lower() in {"1", "true", "yes"}
AUTH_DISABLED = os.environ.get("AUTH_DISABLED", "").strip().lower() in {"1", "true", "yes"}

HOST = os.environ.get("HOST", "0.0.0.0").strip()
PORT = int(os.environ.get("PORT", "8000"))
