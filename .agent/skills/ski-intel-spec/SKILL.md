---
name: ski-intel-spec
description: >-
  北美滑雪研究所的雪场分层清单、情报抓取优先级、必填字段结构与数据真实性铁律。
  当需要抓取、整理、校验或更新北美 Epic 系雪场的雪况、开放率、未来预报、窗口票价、Peak Dates 及政策异动时必须调用本 Skill。
---

# 雪场清单与情报抓取规范 (Ski Intel Spec)

## 1. 监控雪场分级清单

### P1 核心高优雪场（每日必抓 / 优先覆盖）
1. **Whistler Blackcomb**（加拿大 BC）
2. **Vail**（美国 CO）
3. **Park City**（美国 UT）
4. **Breckenridge**（美国 CO）
5. **Beaver Creek**（美国 CO）
6. **Heavenly**（美国 CA/NV，Tahoe）

### P2 次高优雪场（按节奏覆盖 / 大雪或节假日加密抓取）
1. **Keystone**（美国 CO）
2. **Northstar**（美国 CA，Tahoe）
3. **Crested Butte**（美国 CO）
4. **Kirkwood**（美国 CA，Tahoe）
5. **Stowe**（美国 VT，美东）

## 2. 数据来源抓取优先级

严格按以下优先级顺序采集与定稿：
1. **第一优先级（权威主源）**：各雪场官方网站的 Snow & Weather Report / Lift & Terrain Status / Lift Tickets 票价与公告页。
2. **第二优先级（跨雪场聚合主源）**：`epicpass.com`（用于核对 Peak Dates、票务政策、季卡/亲友票规则）。
3. **第三优先级（仅交叉验证）**：OpenSnow / OnTheSnow（**仅用于交叉验证**雪量或预报趋势，不得覆盖官网实时开放状态与票价）。

## 3. 必填情报字段规范

抓取与输出单雪场情报时，必须包含以下字段：

### 3.1 雪况与地形运营字段
- **新雪量（必须同时标注 cm 和 inch）**：
  - 24h 新雪量（例如：`15 cm / 6 in`）
  - 48h 新雪量
  - 7 天累计新雪量
- **雪深（Base Depth）**：同时注明 cm 和 inch（区分山顶/山底如有）
- **开放雪道（Trails / Runs）**：开放数量 / 总数量 + 开放占比（%）
- **开放缆车（Lifts）**：开放数量 / 总数量 + 开放占比（%）
- **地形公园（Terrain Parks）**：开放数量或状态说明
- **未来 3–5 天天气与降雪预报**：简述温度、风速/大风停运风险、预计降雪量（cm & inch）
- **开板 / 闭板日期**：当季实际开板日期与预计闭板日期

### 3.2 政策与票务异动字段
- **窗口票价 / 动态票价参考**：标注查询日期、目标滑行日期及币种（USD / CAD）
- **Peak Dates**：高价/高峰日期区间标注
- **停售 / 调价异动**：是否出现单日票限流停售、大幅涨价或促销变更
- **预约 / 停车公告**：是否强制停车预约（如 Park City / Stowe / Northstar 等常见预约制）、限流或摆渡车调整

## 4. 数据真实性铁律（Zero Fabrication）

- **抓不到的字段一律标注：`未获取`**。
- **绝不允许**用历史旧数据冒充当日数据。
- **绝不允许**根据经验、季节规律或邻近雪场数据猜测补全。
- 每条情报记录必须附带：`scraped_at`（采集时间戳，含时区）与 `source_urls`（实际核验来源链接）。

## 5. 标准输出数据结构（归档至 `data/intel/`）

建议按 `data/intel/YYYY-MM-DD/<resort-slug>.json` 存储：

```json
{
  "resort": "Vail",
  "tier": "P1",
  "scraped_at": "2026-12-07T10:00:00-08:00",
  "source_urls": [],
  "snow": {
    "new_24h": { "cm": "未获取", "inch": "未获取" },
    "new_48h": { "cm": "未获取", "inch": "未获取" },
    "new_7d": { "cm": "未获取", "inch": "未获取" },
    "base_depth": { "cm": "未获取", "inch": "未获取" }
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
    "season_close_date": "未获取"
  },
  "forecast_3_5d": "未获取",
  "policy_and_tickets": {
    "window_price_ref": "未获取",
    "peak_dates": "未获取",
    "price_or_sales_alert": "未获取",
    "parking_and_reservation": "未获取"
  }
}
```
