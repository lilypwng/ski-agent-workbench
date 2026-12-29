---
name: antigravity-daily-post
description: >-
  在 Antigravity 中直接使用当前高阶模型（Carbon / Neon），以线上工作台《每日运营与获客简报》和实采雪况为切入点，
  精撰高转化纯雪票小红书笔记与闲鱼文案，完成合规自检后一键直推至云端工作台并自动截取官网无 Logo 红框封面图。
---

# Antigravity 每日简报精撰直推工作流 (Antigravity Direct Publisher)

> **设计原则**：云端定时任务（GitHub Actions）每日自动抓取 11 家雪场实时雪况并生成《每日纯雪票运营与获客简报》存入工作台；**所有对外高转化帖子均在 Antigravity 内由当前高阶模型（Carbon / Neon）读取每日简报后亲自撰写**，绝不退回低阶 Flash 模型代写。

## 1. 前置必读规范
执行本流程前，必须同时遵守：
- [product-compliance](../product-compliance/SKILL.md)：纯雪票双通道定位（主力：合作旅行社及雪场特惠雪票通道；补充：少量剩余官方 Epic Friend Ticket 亲友票）、零内部代号、必带「低至 5 折」+「具体以实时报价和余位为准」、零违禁词、严禁提及「房态」及已下线的酒店/酒票套餐。
- [xhs-copywriter](../xhs-copywriter/SKILL.md)：V1/V2 去广告四段式小红书骨架（350–550 字）与闲鱼结构化纯雪票文案规范。

## 2. 标准 4 步执行 SOP

### Step 1｜拉取工作台最新《每日运营与获客简报》与实采雪况
运行以下命令读取云端工作台最新简报与 11 家 P1/P2 雪场实采雪况（默认从根目录 `.env` 或环境变量读取 `WORKBENCH_URL` 与 `WORKBENCH_INGEST_TOKEN`）：

```bash
python scripts/antigravity_publish.py fetch-briefing
```
- 若当日尚未生成最新简报，可加 `--refresh-briefing` 现场触发一次过去 24h 全网与小红书热点检索简报。
- **严守数据真实性铁律**：实采雪况中标为「未获取」的字段严禁编造数字。

### Step 2｜使用当前 Antigravity 模型精撰高转化帖子
结合简报中的「最新雪况与票务痛点」「小红书高频搜索词」「防限流合规提醒」与「高转化选题建议」，默认撰写 **3 篇不同切入点的小红书笔记 + 1–2 篇闲鱼纯雪票商品文案**（除非用户指定篇数）：
1. **切入点差异化**：
   - **暴雪/雪况追粉向**：挑选当日 24h/7d 新雪或雪底最炸裂的雪场（如 Whistler / Tahoe Northstar & Kirkwood / Park City），痛点切入「临时追粉没季卡，窗口买单日票太肉疼」。
   - **Peak Dates 锁卡/窗口天价自救向**：切入圣诞跨年/MLK/总统日高峰期普通卡受限（Restricted）或窗口票飙到 `$300+` 的痛点，对比合作旅行社及雪场特惠雪票通道（不限名额、不受锁卡限制）叠加少量亲友票余量。
   - **留学生多人组局/防租卡封号避坑向**：切入 3–8 人组局怕租别人季卡在闸机被平板查照片封卡拉黑的真实焦虑，讲清正规实名出票机制。
2. **输出 JSON 结构**（保存至 `data/drafts/YYYY-MM-DD_antigravity.json`）：

```json
{
  "posts": [
    {
      "platform": "xhs",
      "date": "2026-12-28",
      "tier": "P1",
      "resort": "Whistler Blackcomb",
      "category": "每日雪况",
      "product": "B+C",
      "coverSuggestion": "Whistler 官网单日窗口票价原生截图，红框圈出成人原价，截图内极简红字标注（零官方Logo）",
      "coverNote": "暴雪冲粉别硬买\n合作通道省一半！",
      "title": "标题严格≤20字（严禁超20字/内部代号/违禁词）",
      "body": "完整四段式正文 + 话题标签（必须含“低至 5 折”与“具体以实时报价和余位为准”，严禁含“房态”）"
    }
  ]
}
```
> 注：1) **小红书 `title` 总字符数（含中英文、数字、标点、Emoji）必须严格 `≤ 20 字`（最佳 16–19 字）**，超 20 字会被 `compliance_check.py` 强制拦截；2) `coverNote` 为两行截图内极简红字（用 `\n` 分隔，每行不超过 9 个字），用于自动生成红框封面图。

### Step 3｜本地合规排雷 + 一键直推工作台 + 自动挂载官网红框封面
运行直推命令：

```bash
python scripts/antigravity_publish.py publish --file data/drafts/YYYY-MM-DD_antigravity.json --replace-flash-today
```
该命令会自动完成：
1. 逐篇执行合规扫描（内部代号泄密、平台风控词、广告法/停办酒店禁词、必带免责声明），任一篇不通过即拦截；
2. 自动清理同日未被代理认领的旧 Flash 自动草稿（`--replace-flash-today`）；
3. 批量推送到线上工作台（明确标注当前生成模型，如 `✨ Gemini Carbon 精撰直推`）；
4. 自动启动无头浏览器截取对应雪场官网无 Logo 票价卡片，合成红框 + 红箭头 + `coverNote` 封面，上传并绑定到每篇新小红书帖子。

### Step 4｜向主理人汇报上架结果
简要列出本次推送的帖子标题、切入痛点、合规状态以及自动生成的红框封面窗口原价对比，方便主理人及代理直接在工作台取稿发布。
