from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
INTEL_DIR = BASE_DIR / "data" / "intel"
LOG_PATH = INTEL_DIR / "scrape_intel.log"

INTEL_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("scrape_ski_intel")

RESORTS: list[dict[str, str]] = [
    {"slug": "whistler-blackcomb", "name": "Whistler Blackcomb", "tier": "P1", "base_url": "https://www.whistlerblackcomb.com", "tz": "America/Vancouver"},
    {"slug": "vail", "name": "Vail", "tier": "P1", "base_url": "https://www.vail.com", "tz": "America/Denver"},
    {"slug": "park-city", "name": "Park City", "tier": "P1", "base_url": "https://www.parkcitymountain.com", "tz": "America/Denver"},
    {"slug": "breckenridge", "name": "Breckenridge", "tier": "P1", "base_url": "https://www.breckenridge.com", "tz": "America/Denver"},
    {"slug": "beaver-creek", "name": "Beaver Creek", "tier": "P1", "base_url": "https://www.beavercreek.com", "tz": "America/Denver"},
    {"slug": "heavenly", "name": "Heavenly", "tier": "P1", "base_url": "https://www.skiheavenly.com", "tz": "America/Los_Angeles"},
    {"slug": "keystone", "name": "Keystone", "tier": "P2", "base_url": "https://www.keystoneresort.com", "tz": "America/Denver"},
    {"slug": "northstar", "name": "Northstar", "tier": "P2", "base_url": "https://www.northstarcalifornia.com", "tz": "America/Los_Angeles"},
    {"slug": "crested-butte", "name": "Crested Butte", "tier": "P2", "base_url": "https://www.skicrestedbutte.com", "tz": "America/Denver"},
    {"slug": "kirkwood", "name": "Kirkwood", "tier": "P2", "base_url": "https://www.kirkwood.com", "tz": "America/Los_Angeles"},
    {"slug": "stowe", "name": "Stowe", "tier": "P2", "base_url": "https://www.stowe.com", "tz": "America/New_York"},
]

ANTIBOT_MARKERS = ("access denied", "verify you are human", "cf-turnstile", "g-recaptcha", "hcaptcha")


def _val_or_missing(v: Any) -> str:
    if v is None:
        return "未获取"
    s = str(v).strip()
    return s if s else "未获取"


def _snow_pair(obj: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(obj, dict):
        return {"cm": "未获取", "inch": "未获取"}
    return {
        "cm": _val_or_missing(obj.get("Centimeters")),
        "inch": _val_or_missing(obj.get("Inches")),
    }


def _scrape_single_resort(context: Any, resort: dict[str, str]) -> dict[str, Any]:
    tz_local = ZoneInfo(resort["tz"])
    tz_bj = ZoneInfo("Asia/Shanghai")
    now_local = datetime.now(tz_local)
    now_bj = datetime.now(tz_bj)

    snow_url = f"{resort['base_url']}/the-mountain/mountain-conditions/snow-and-weather-report.aspx"
    terrain_url = f"{resort['base_url']}/the-mountain/mountain-conditions/terrain-and-lift-status.aspx"

    record: dict[str, Any] = {
        "resort": resort["name"],
        "slug": resort["slug"],
        "tier": resort["tier"],
        "scraped_at": now_local.isoformat(timespec="seconds"),
        "scraped_at_local": now_local.strftime("%Y-%m-%d %H:%M %Z"),
        "scraped_at_beijing": now_bj.strftime("%Y-%m-%d %H:%M 北京"),
        "source_urls": [],
        "snow": {
            "new_24h": {"cm": "未获取", "inch": "未获取"},
            "new_48h": {"cm": "未获取", "inch": "未获取"},
            "new_7d": {"cm": "未获取", "inch": "未获取"},
            "base_depth": {"cm": "未获取", "inch": "未获取"},
            "conditions": "未获取",
            "resort_updated": "未获取",
        },
        "operations": {
            "trails_open": "未获取",
            "trails_total": "未获取",
            "trails_pct": "未获取",
            "lifts_open": "未获取",
            "lifts_total": "未获取",
            "lifts_pct": "未获取",
            "terrain_parks": "未获取",
            "season_open_date": "未获取",
            "season_close_date": "未获取",
        },
        "forecast_3_5d": "未获取",
        "policy_and_tickets": {
            "window_price_ref": "未获取",
            "peak_dates": "2026-11-27~11-28, 2026-12-26~12-31, 2027-01-16, 2027-02-13~02-14 (Epic Pass 官网公布)",
            "price_or_sales_alert": "未获取",
            "parking_and_reservation": "未获取",
        },
    }

    page = context.new_page()
    try:
        # 1. Snow & Weather Report
        try:
            resp = page.goto(snow_url, wait_until="domcontentloaded", timeout=22000)
            page.wait_for_timeout(2500)
            status = resp.status if resp else 0
            body_low = (page.inner_text("body") or "")[:300].lower()
            if status < 400 and not any(m in body_low for m in ANTIBOT_MARKERS):
                record["source_urls"].append(snow_url)
                snow_data = page.evaluate(
                    """() => {
                        const fr = window.FR || {};
                        return {
                            snow: fr.snowReportData || null,
                            forecasts: fr.forecasts || null
                        };
                    }"""
                )
                sr = (snow_data or {}).get("snow")
                if isinstance(sr, dict):
                    record["snow"]["new_24h"] = _snow_pair(sr.get("TwentyFourHourSnowfall"))
                    record["snow"]["new_48h"] = _snow_pair(sr.get("FortyEightHourSnowfall"))
                    record["snow"]["new_7d"] = _snow_pair(sr.get("SevenDaySnowfall"))
                    record["snow"]["base_depth"] = _snow_pair(sr.get("BaseDepth"))
                    record["snow"]["conditions"] = _val_or_missing(sr.get("OverallSnowConditions"))
                    record["snow"]["resort_updated"] = _val_or_missing(sr.get("LastUpdatedText"))

                fc_raw = (snow_data or {}).get("forecasts")
                fc_list: list[Any] = []
                if isinstance(fc_raw, list):
                    for entry in fc_raw:
                        if isinstance(entry, dict) and isinstance(entry.get("ForecastData"), list):
                            fc_list.extend(entry["ForecastData"])
                        elif isinstance(entry, dict):
                            fc_list.append(entry)
                elif isinstance(fc_raw, dict) and isinstance(fc_raw.get("ForecastData"), list):
                    fc_list = fc_raw["ForecastData"]

                if fc_list:
                    days = []
                    for d in fc_list[:5]:
                        if not isinstance(d, dict):
                            continue
                        raw_dt = str(d.get("Date") or d.get("Day") or "").strip()
                        dt = raw_dt[:10] if "T" in raw_dt else raw_dt
                        cond = str(
                            d.get("WeatherShortDescription")
                            or d.get("WeatherDescription")
                            or d.get("Description")
                            or d.get("Conditions")
                            or ""
                        ).strip()
                        hi = str(d.get("HighTempImperial") or d.get("HighTempF") or d.get("High") or "").strip()
                        lo = str(d.get("LowTempImperial") or d.get("LowTempF") or d.get("Low") or "").strip()
                        snow_in = str(
                            d.get("SnowFallDay")
                            or d.get("NewSnowImperial")
                            or d.get("SnowFallInches")
                            or d.get("Snowfall")
                            or ""
                        ).strip()
                        # Never emit a bare timestamp when weather/temp/snow details are all absent
                        if not (cond or hi or lo or (snow_in and snow_in not in {"0", "0.0"})):
                            continue
                        seg = f"{dt}: {cond}".strip(": ")
                        if hi or lo:
                            seg += f" ({lo}~{hi}°F)"
                        if snow_in and snow_in not in {"0", "0.0"}:
                            seg += f" [预计雪:{snow_in}in]"
                        if seg.strip():
                            days.append(seg)
                    if days:
                        record["forecast_3_5d"] = " | ".join(days)
        except Exception as exc:
            logger.warning("%s snow report failed: %s", resort["name"], exc)

        # 2. Terrain & Lift Status
        try:
            resp2 = page.goto(terrain_url, wait_until="domcontentloaded", timeout=22000)
            page.wait_for_timeout(2500)
            status2 = resp2.status if resp2 else 0
            body_low2 = (page.inner_text("body") or "")[:300].lower()
            if status2 < 400 and not any(m in body_low2 for m in ANTIBOT_MARKERS):
                record["source_urls"].append(terrain_url)
                t_data = page.evaluate(
                    """() => {
                        const fr = window.FR || {};
                        const feed = fr.TerrainStatusFeed || null;
                        if (!feed) return null;
                        const lifts = Array.isArray(feed.Lifts) ? feed.Lifts : [];
                        const liftsOpen = lifts.filter(l => /open/i.test(l.Status || '')).length;
                        const liftsScheduled = lifts.filter(l => /scheduled/i.test(l.Status || '')).length;
                        const liftsHold = lifts.filter(l => /hold|wind/i.test(l.Status || '')).length;
                        const areas = Array.isArray(feed.GroomingAreas) ? feed.GroomingAreas : [];
                        let trails = [];
                        areas.forEach(a => { if (Array.isArray(a.Trails)) trails = trails.concat(a.Trails); });
                        const trailsOpen = trails.filter(t => t.IsOpen === true || /open/i.test(t.Status || '')).length;
                        const parks = Array.isArray(feed.TerrainParks) ? feed.TerrainParks : [];
                        const parksOpen = parks.filter(p => p.IsOpen === true || /open/i.test(p.Status || '')).length;
                        return {
                            liftsOpen,
                            liftsScheduled,
                            liftsHold,
                            liftsTotal: lifts.length,
                            trailsOpen,
                            trailsTotal: trails.length,
                            parksOpen,
                            parksTotal: parks.length
                        };
                    }"""
                )
                if isinstance(t_data, dict):
                    lt = t_data.get("liftsTotal") or 0
                    lo = t_data.get("liftsOpen") or 0
                    ls = t_data.get("liftsScheduled") or 0
                    lh = t_data.get("liftsHold") or 0
                    tt = t_data.get("trailsTotal") or 0
                    to = t_data.get("trailsOpen") or 0
                    pt = t_data.get("parksTotal") or 0
                    po = t_data.get("parksOpen") or 0
                    if lt > 0:
                        record["operations"]["lifts_open"] = str(lo)
                        record["operations"]["lifts_total"] = str(lt)
                        if lo == 0 and ls > 0:
                            record["operations"]["lifts_pct"] = f"开山前待开启(预计{ls}/{lt})"
                        elif lh > 0:
                            record["operations"]["lifts_pct"] = f"{round(lo * 100 / lt)}%(风停暂缓{lh}条)"
                        else:
                            record["operations"]["lifts_pct"] = f"{round(lo * 100 / lt)}%"
                    if tt > 0:
                        record["operations"]["trails_open"] = str(to)
                        record["operations"]["trails_total"] = str(tt)
                        record["operations"]["trails_pct"] = f"{round(to * 100 / tt)}%"
                    if pt > 0:
                        record["operations"]["terrain_parks"] = f"{po}/{pt} 开放"
        except Exception as exc:
            logger.warning("%s terrain status failed: %s", resort["name"], exc)

    finally:
        page.close()

    return record


def scrape_all(tiers: tuple[str, ...] = ("P1", "P2")) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    tz_bj = ZoneInfo("Asia/Shanghai")
    tz_mt = ZoneInfo("America/Denver")
    now_bj = datetime.now(tz_bj)
    now_mt = datetime.now(tz_mt)
    today_str = now_bj.strftime("%Y-%m-%d")

    targets = [r for r in RESORTS if r["tier"] in tiers]
    results: list[dict[str, Any]] = []

    with sync_playwright() as p:
        browser = None
        for kwargs in (
            {"channel": "chrome", "headless": True},
            {"channel": "msedge", "headless": True},
            {"headless": True},
        ):
            try:
                browser = p.chromium.launch(**kwargs, args=["--disable-blink-features=AutomationControlled"])
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("无法启动无头浏览器")

        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        try:
            for r in targets:
                logger.info("抓取 [%s] %s ...", r["tier"], r["name"])
                item = _scrape_single_resort(context, r)
                results.append(item)
        finally:
            context.close()
            browser.close()

    payload = {
        "date": today_str,
        "fetchTime": f"{now_mt.strftime('%Y-%m-%d %H:%M %Z')} / 北京 {now_bj.strftime('%H:%M')}",
        "resorts": results,
    }

    out_dir = INTEL_DIR / today_str
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "daily_intel.json"
    md_path = out_dir / "daily_intel.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# 北美 Epic 雪场每日雪况与政策情报 ({today_str})",
        f"> 抓取时间：{payload['fetchTime']}｜铁律：未抓到字段一律标「未获取」",
        "",
    ]
    for it in results:
        sn = it["snow"]
        op = it["operations"]
        lines.append(
            f"### [{it['tier']}] {it['resort']}（当地 {it['scraped_at_local']} / 北京 {it['scraped_at_beijing']}）\n"
            f"- 新雪量：24h {sn['new_24h']['cm']}cm ({sn['new_24h']['inch']}in) | 48h {sn['new_48h']['cm']}cm ({sn['new_48h']['inch']}in) | 7d {sn['new_7d']['cm']}cm ({sn['new_7d']['inch']}in)\n"
            f"- 雪底：{sn['base_depth']['cm']}cm ({sn['base_depth']['inch']}in) | 雪况：{sn['conditions']}\n"
            f"- 开放率：雪道 {op['trails_open']}/{op['trails_total']} ({op['trails_pct']}) | 缆车 {op['lifts_open']}/{op['lifts_total']} ({op['lifts_pct']}) | 地形公园：{op['terrain_parks']}\n"
            f"- 未来预报：{it['forecast_3_5d']}\n"
            f"- Peak Dates：{it['policy_and_tickets']['peak_dates']}\n"
        )
    md_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("情报已归档: %s & %s", json_path, md_path)
    return payload


def push_intel_to_workbench(
    payload: dict[str, Any],
    api_base: str = "http://127.0.0.1:8000",
    token: str = "",
) -> dict[str, Any]:
    resorts_lines = []
    for it in payload["resorts"]:
        sn = it["snow"]
        op = it["operations"]
        resorts_lines.append(
            f"• {it['resort']} ({it['tier']}): "
            f"24h {sn['new_24h']['cm']}cm({sn['new_24h']['inch']}in) / "
            f"48h {sn['new_48h']['cm']}cm({sn['new_48h']['inch']}in) / "
            f"7d {sn['new_7d']['cm']}cm({sn['new_7d']['inch']}in) / "
            f"雪底 {sn['base_depth']['cm']}cm({sn['base_depth']['inch']}in)｜"
            f"道 {op['trails_open']}/{op['trails_total']}({op['trails_pct']}) · "
            f"缆车 {op['lifts_open']}/{op['lifts_total']}({op['lifts_pct']})｜"
            f"{sn['conditions']}"
        )

    intel_item = {
        "id": f"intel-{payload['date']}-auto",
        "date": payload["date"],
        "fetchTime": payload["fetchTime"],
        "summary": (
            "【每日 P1/P2 官网实采情报】26/27 Epic Peak Dates：11/27-11/28、12/26-12/31、1/16、2/13-2/14。"
            "Epic Friend Ticket 无 Blackout Date 限制，票面最后一天 17:00 MT 前可退，消费可抵扣次年季卡（未抓到字段已标「未获取」）。"
        ),
        "resortsText": "\n".join(resorts_lines),
    }

    headers = {"X-Ingest-Token": token.strip()} if token.strip() else {}
    try:
        with httpx.Client(timeout=25.0, trust_env=False) as client:
            resp = client.post(
                f"{api_base.rstrip('/')}/api/intel",
                json=intel_item,
                headers=headers,
            )
            resp.raise_for_status()
            logger.info("已通过 HTTP 推送每日情报至工作台: %s", intel_item["id"])
            return intel_item
    except httpx.RequestError as exc:
        if api_base.startswith("https://"):
            raise
        logger.info("本地工作台服务未运行 (%s)，切换为离线直写数据库模式...", exc)
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from backend.db import store

        store.init_and_seed()
        store.upsert_intel(intel_item)
        logger.info("已离线直写每日情报至数据库 (%s): %s", store.mode, intel_item["id"])
        return intel_item


def main() -> int:
    import os

    parser = argparse.ArgumentParser(description="北美滑雪研究所｜P1/P2 雪场每日情报抓取脚本")
    parser.add_argument("--api-base", default=os.environ.get("WORKBENCH_URL", "http://127.0.0.1:8000"), help="工作台后端地址")
    parser.add_argument("--token", default=os.environ.get("WORKBENCH_INGEST_TOKEN", ""), help="云端工作台 X-Ingest-Token")
    parser.add_argument("--no-push", action="store_true", help="仅保存本地 JSON/MD，不推送至工作台")
    args = parser.parse_args()

    payload = scrape_all()
    if not args.no_push:
        try:
            push_intel_to_workbench(payload, api_base=args.api_base, token=args.token)
        except Exception as exc:
            logger.warning("推送情报至工作台失败（本地文件已保存）: %s", exc)
    print(json.dumps({"date": payload["date"], "count": len(payload["resorts"]), "fetchTime": payload["fetchTime"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
