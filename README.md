# 🏔️ SkiAgent Workbench｜北美滑雪研究所多人在线运营与代理增长工作台

> **一套面向北美滑雪内容与渠道运营团队的「本地即用 + 一键上云」全栈 AI 工作台与自动化情报流水线。**  
> 基于 **Python FastAPI + SQLite / Supabase + SSE 实时同步 + Playwright + Pillow** 构建，支持多人防撞车认领、合规违禁词实时排雷、官网票价自动截屏与截图内红框标注封面合成。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.108%2B-009688.svg)](https://fastapi.tiangolo.com/)

---

## ✨ 核心功能亮点

### 1. 多人在线工作台（7 大核心板块，零删减）
- **📕 小红书自取区**：支持 **雪卡 → 雪场 P1/P2/P3 → 4 类内容 + 内部产品标签** 三级筛选、按日期升降序、主图缩略预览与高清灯箱一键下载、一键复制标题/正文、合规自检、复盘数据填报。
- **🐟 闲鱼自取区**：独立上架池，按雪场与产品筛选，一键复制标题/正文、防撞车锁单。
- **📥 定时任务与情报池**：
  - **⚡ 零改写直通入库**：100% 保留原稿文字，仅做结构拆分与合规扫描。
  - **✨ AI 智能仿写生成**：内置 **3 模型智能回退链**、**Few-Shot 范文锚点库** 与 **云端可编辑 System Prompt 内核**。
  - **🔌 自动入库接口 (`POST /api/posts/batch`)**：定时脚本生成的文案与封面图自动推送上架，全员浏览器通过 SSE 实时可见。
- **📦 产品库与合规红线**：内部产品编号 vs 对外客户大白话翻译对照表 + 4 项实时排雷检测器（内部代号泄密、平台风控词、广告法禁词、必带免责声明）。
- **🔥 爆款分析与复盘**：支持上传后台数据截图（持久化存储）、多模态 AI 爆款拆解、一键沉淀为范文锚点、一键上架小红书自取区。
- **💬 销售话术区**：内置完整代理商 9 大场景话术，支持在线编辑、分类筛选及 ⭐ 标星自动同步至 SOP 手册。
- **📘 代理商 SOP 手册**：模块 1–4 在线编辑、模块 5 自动汇总标星话术，支持一键复制与导出 Markdown（`.md`）。
- **🖼️ 内置原生红框封面工坊**：原图比例直出，支持双红框、直指红箭头与截图内多行红字拖拽标注，零官方 Logo。

### 2. 解决纯静态网页版的 3 大痛点
1. **原子级多人防撞车**：认领锁单在数据库层采用条件原子更新，多人同时点击时后手自动拦截（`409 Conflict`）并实时同步「🔒 已被 XXX 取走」与时间戳。
2. **全站真实持久化与安全删除**：SQLite（WAL 模式）本地持久化，支持一键通过环境变量无缝切换至 **Supabase (PostgreSQL)**；全站删除均带二次确认并真正清理数据库。
3. **离线直写数据库兜底**：所有自动化推送脚本优先调用本地 FastAPI 接口触发 SSE 实时广播；若触发定时任务时 `8000` 端口未启动，自动降级直写数据库，下次打开工作台立即可见。

### 3. 自动化情报与出图脚本 (`scripts/`)
- **`scripts/scrape_ski_intel.py`**：Playwright 自动抓取北美 Epic P1（6 家）+ P2（5 家）雪场官网雪况（24h/48h/7d cm & inch 双单位、雪深、开放雪道/缆车占比），抓不到严格标注「未获取」，绝不编造。
- **`scripts/auto_cover.py`**：Playwright 自动访问指定雪场官网 Lift Tickets 页截取干净票价卡片（支持 USD/CAD 双币种与成人/儿童双价识别，遇反爬记录日志并提示「需手动补图」），Pillow 4 倍超采样在截图内部绘制实心红框、直指红箭头与极简红字标注，自动绑定工作台帖子。
- **`scripts/compliance_check.py`**：自动化合规质检 CLI，拦截内部代号、风控违禁词与缺失免责声明。
- **`scripts/push_to_workbench.py`**：标准化批次文案与情报入库客户端（支持 HTTP + 离线 DB 兜底）。

---

## 📁 目录结构

```text
.
├── AGENTS.md                       # AI Agent 项目记忆规则与按需 Skill 路由表
├── .agent/skills/                  # 模块化业务 Skills（渐进式加载）
│   ├── product-compliance/         # 产品矩阵与全平台合规红线
│   ├── xhs-copywriter/             # 去广告小红书/闲鱼写作内核与履约 SOP 话术库
│   └── ski-intel-spec/             # P1/P2 雪场清单、抓取优先级与真实性铁律
├── backend/                        # FastAPI 后端（REST API + SSE + SQLite/Supabase）
├── web/                            # 单文件清爽极简前端（Tailwind CSS + Lucide）
├── scripts/                        # 情报抓取、红框封面合成、合规自检与自动入库脚本
├── docs/                           # Supabase 建表脚本等架构文档
├── Dockerfile                      # 一键容器化部署
├── requirements.txt                # Python 依赖清单
├── .env.example                    # 环境变量配置模板
└── start_workbench.ps1             # Windows 一键启动脚本
```

---

## 🚀 快速开始

### 1. 环境准备
需要 **Python 3.11+**（如需运行官网自动抓图脚本，建议本机已安装 Chrome 或 Edge 浏览器）。

```bash
# 安装后端与图像处理依赖
pip install -r requirements.txt

# 如需启用官网自动抓图脚本（scrape_ski_intel.py / auto_cover.py）
pip install playwright
```

### 2. 启动本地工作台（Windows PowerShell）

```powershell
# 方式一：一键启动并自动打开浏览器
.\start_workbench.ps1

# 方式二：命令行启动
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

启动后在浏览器访问：**http://localhost:8000**（首次启动会自动在 `data/workbench.db` 初始化 SQLite 数据库与演示数据）。

### 3. 运行自动化脚本示例

```powershell
# 1. 抓取 P1/P2 11 家雪场最新官网雪况并写入工作台情报池
python scripts/scrape_ski_intel.py

# 2. 官网自动截屏 + 截图内红框封面合成（支持 vail / whistler / heavenly / park-city 等）
python scripts/auto_cover.py --resort vail --date 2026-12-26 --note "圣诞周千万别硬买\n！！！"

# 3. 合规自检与批量入库
python scripts/compliance_check.py data/drafts/your_batch.json
python scripts/push_to_workbench.py --mode posts --file data/drafts/your_batch.json
```

---

## ☁️ 一键上云部署（Docker + Supabase）

1. 在 Supabase SQL Editor 中执行 [docs/supabase_schema.sql](./docs/supabase_schema.sql) 完成建表。
2. 复制 `.env.example` 为 `.env`（或在云平台环境变量中配置）：
   ```env
   GEMINI_API_KEY=your_gemini_api_key
   SUPABASE_URL=https://your-project.supabase.co
   SUPABASE_SERVICE_KEY=your_service_role_key
   ```
3. 使用自带的 `Dockerfile` 部署至 Render / Railway / Fly.io / Cloud Run：
   ```bash
   docker build -t ski-agent-workbench .
   docker run -p 8000:8000 --env-file .env ski-agent-workbench
   ```

---

## 🛡️ 合规与安全边界声明

- 本项目**仅用于**公开雪场信息采集、内部运营文案辅助、封面图合成及团队内部工作台协作。
- 本项目**不包含、亦不支持**任何自动登录、自动发帖、自动评论或绕过第三方平台反爬/验证机制的脚本。
- 请务必遵守目标雪场官网与内容平台的服务条款及广告合规规范，严禁在任何对外素材中未经授权使用第三方品牌官方 Logo。

## 📄 License

本项目基于 [MIT License](./LICENSE) 开源。
