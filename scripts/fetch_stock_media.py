from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STOCK_DIR = BASE_DIR / "assets" / "media_library" / "stock_cc0"
STOCK_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": "SkiAgentWorkbench/1.0 (https://github.com/lilypwng/ski-agent-workbench; royalty-free-media)"
}

# Winter-snow ski queries on Wikimedia Commons (strictly snow slopes & chairlifts)
DEFAULT_QUERIES = [
    ("vail", "Vail", "Vail Colorado ski slope snow"),
    ("whistler", "Whistler Blackcomb", "Whistler ski snow lift"),
    ("tahoe", "Heavenly", "Tahoe ski slope snow"),
    ("park-city", "Park City", "Utah ski powder snow"),
    ("stowe", "Stowe", "Vermont ski slope snow"),
]


def fetch_commons_photos(limit_per_resort: int = 2, clean: bool = False) -> list[dict[str, str]]:
    manifest_path = STOCK_DIR / "manifest.json"
    if clean:
        for old in STOCK_DIR.glob("*_commons_*"):
            old.unlink(missing_ok=True)
        existing: list[dict[str, str]] = []
    else:
        existing = []
        if manifest_path.exists():
            try:
                existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                existing = []

    existing_files = {x.get("file") for x in existing}
    existing_by_slug: dict[str, int] = {}
    for x in existing:
        sl = str(x.get("slug") or "")
        if (STOCK_DIR / str(x.get("file") or "")).exists():
            existing_by_slug[sl] = existing_by_slug.get(sl, 0) + 1

    for slug, resort, query in DEFAULT_QUERIES:
        if existing_by_slug.get(slug, 0) >= limit_per_resort:
            print(f"SKIP {slug}: already has {existing_by_slug[slug]} photos")
            continue
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": "6",
                "gsrsearch": query,
                "gsrlimit": "15",
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": "1200",
            }
        )
        url = f"https://commons.wikimedia.org/w/api.php?{params}"
        try:
            data = json.loads(
                urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=20)
                .read()
                .decode("utf-8")
            )
        except Exception as exc:
            print(f"API_ERR {slug}: {exc}")
            continue
        pages = (data.get("query") or {}).get("pages") or {}
        picked = existing_by_slug.get(slug, 0)
        for _, page in pages.items():
            if picked >= limit_per_resort:
                break
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            mime = info.get("mime", "")
            if mime not in ("image/jpeg", "image/png"):
                continue
            w, h = int(info.get("width") or 0), int(info.get("height") or 0)
            if w < 800 or h < 500:
                continue
            meta = info.get("extmetadata") or {}
            lic = (meta.get("LicenseShortName") or {}).get("value", "")
            if not any(k in lic.upper() for k in ("CC", "PUBLIC DOMAIN", "PD")):
                continue
            title = str(page.get("title", "")).replace("File:", "")
            bad_words = ("logo", "map", "sign", "emblem", "ticket", "chart", "flag", "diagram", "summer", "august", "july", "june", "autumn", "fall", "satellite", "iss", "portrait", "museum", "olympic")
            if any(bad in title.lower() for bad in bad_words):
                continue
            ext = ".jpg" if mime == "image/jpeg" else ".png"
            fname = f"{slug}_commons_{picked + 1}{ext}"
            if fname in existing_files:
                picked += 1
                continue
            thumb_url = info.get("thumburl") or info.get("url")
            try:
                time.sleep(0.5)
                img_bytes = urllib.request.urlopen(
                    urllib.request.Request(thumb_url, headers=HEADERS), timeout=25
                ).read()
                (STOCK_DIR / fname).write_bytes(img_bytes)
                picked += 1
                existing_files.add(fname)
                existing.append(
                    {
                        "file": fname,
                        "resort": resort,
                        "slug": slug,
                        "source": "Wikimedia Commons",
                        "license": lic,
                        "sourceUrl": info.get("descriptionurl", ""),
                        "origTitle": title,
                    }
                )
                print(f"OK {slug} -> {fname} ({len(img_bytes) // 1024}KB, {lic}) | {title[:60]}")
            except Exception as exc:
                print(f"DL_ERR {title}: {exc}")

    manifest_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    return existing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="抓取 Wikimedia Commons 冬季实雪免版权北美雪场实拍图")
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--clean", action="store_true", help="清空旧抓图重新按冬季雪道分类抓取")
    args = parser.parse_args()
    items = fetch_commons_photos(limit_per_resort=args.limit, clean=args.clean)
    print(f"TOTAL_MANIFEST_ITEMS: {len(items)}")
