# Rock PVP Helper Backend

这是“洛克王国世界 PVP 战斗信息获取与敌方配置推算系统”的 FastAPI 后端。

当前版本重点完成 **手动输入 MVP 后端闭环 + 实时面板反推闭环**：己方配置、战斗阵容、敌方面板估计、统一状态实例、伤害事件记录、状态快照、数据管线管理接口、Observation API、普通攻击伤害计算和 RuleResolver 雏形。

## 常用命令

Windows CMD 推荐使用双引号：

```bash
python -m pip install -e ".[dev]"
python -m alembic upgrade head
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8001 --access-log --log-level info
python -m pytest -q
```

> `app.seed.minimal_seed` 已废弃为示例种子入口；当前仅兼容性地补齐 30 种核心性格，不再插入示例精灵/技能/状态。

## 当前已包含

- FastAPI 应用入口与 API v1 路由。
- SQLAlchemy 2.x ORM 模型与 Alembic 迁移。
- SQLite PRAGMA 初始化。
- 静态规则查询：精灵、技能、性格、状态。
- 己方配置管理：`/api/v1/player-builds`。
- 战斗流程：创建战斗、录入阵容、进入战斗、切换精灵。
- 敌方面板估计：`/api/v1/estimates/*`，支持默认配置、估计 evidence 和实时约束展示。
- 统一状态实例：手动施加、手动移除、切换清除/保留。
- 伤害事件记录：支持单次伤害、动画多段最终总伤害、连击伤害。
- 资源变化事件记录：支持治疗、能量获得、能量消耗等手动事实。
- 战斗时间线：按回合聚合技能、伤害、状态和资源变化等事件。
- 普通攻击伤害计算：支持最小普通攻击公式；上下文缺失时仍返回 `formula_unavailable`。
- RuleResolver 雏形：支持技能基础信息、本系、属性克制、双属性合并、应对倍率和基础减伤解析。
- 核心默认技能：后端启动时幂等补齐“聚能”（`core_skill_focus_energy`），所有精灵运行时初始能量为 10，聚能能耗 0，使用后增加 5 能量。
- Observation API：`POST /api/v1/observations/{battle_id}`，可根据观测事件更新 `EnemyPanelEstimate` 属性约束、unknown factors 和 evidence。
- 旧候选空间策略已删除：`/api/v1/candidates/*` 不再挂载，旧候选代码已删除，`build_candidate` / `calculation_cache` 由 Alembic `0006_drop_legacy_candidate_tables` 删除。
- 数据管线管理接口：远程检查、远程同步、本地 cleaned JSON 导入。

## 手动输入 MVP 流程

1. `alembic upgrade head` 确保数据库结构最新。
2. 在设置页导入完整公共 ZIP，准备精灵、技能、性格、状态等资料。
3. 创建己方精灵配置。
4. 创建战斗。
5. 录入双方阵容；己方使用 `build_id`，敌方使用 `elf_id`。
6. 系统为敌方精灵自动初始化实时面板估计档案和默认展示配置。
7. 确认双方首发，进入战斗阶段。
8. 手动记录技能、伤害、状态变化、切换、资源变化等事件。
9. 每个关键事件生成状态快照。
10. 伤害录入可进一步提交 observation，由后端更新敌方 HP、攻防、速度等实时约束。
11. 公式或上下文存在未知因素时，只记录 unknown/evidence，不收窄属性范围。

## 重要边界

当前版本不会自动识图，也不会自动推荐出招。伤害计算已具备普通攻击最小公式和规则解析雏形，但完整真实伤害体系仍未全部实现；状态伤害、星陨、复杂技能分支、天气/状态 modifier 等仍需继续接入。实时反推默认只写可解释约束和 evidence，不因未验证公式或未知因素收窄属性范围。

阵容录入当前采用“每方最多 6 只”的校验，不强制必须 6 只，便于开发、联调和非完整阵容测试。

## 本机调试

正式数据通过「设置 → 离线数据包」导入。后端启动不访问爬虫，旧 `ROCOM_AUTO_UPDATE_*` 开关不再生效。调试时从本机打开「设置 → 连接与管理 → 本机维护工具」。以下旧接口仅限本机调用，单个数据包任务的进度查询沿用数据包权限。

调试流程如下。

```text
检查远程列表是否可能有新增
↓
执行 dry-run 同步或 dry-run 本地导入
↓
查看 import_summary / warnings
↓
确认后 commit=true 写库
```

### 管理接口

```text
POST /api/v1/admin/data-updates/rocom/check
POST /api/v1/admin/data-updates/rocom/sync
POST /api/v1/admin/data-updates/rocom/import-local
GET  /api/v1/admin/data-updates/rocom/jobs/{job_id}
GET  /api/v1/admin/data-updates/rocom/jobs
```

如果配置了 `ADMIN_UPDATE_TOKEN`，以上接口需要请求头：

```text
X-Admin-Token: <your-token>
```

### 只检查是否可能有新增精灵

```bash
curl -X POST http://localhost:8001/api/v1/admin/data-updates/rocom/check \
  -H "Content-Type: application/json" \
  -d '{"limit": 0, "include_new_elves_limit": 100}'
```

该接口只抓取图鉴列表页，不抓详情页、不清洗、不写库。它适合判断“是否可能有新增精灵”。详情页字段变化仍需 dry-run 同步确认。

### 远程同步 dry-run

```bash
curl -X POST http://localhost:8001/api/v1/admin/data-updates/rocom/sync \
  -H "Content-Type: application/json" \
  -d '{"commit": false, "limit": 10, "force": false}'
```

确认后提交：

```bash
curl -X POST http://localhost:8001/api/v1/admin/data-updates/rocom/sync \
  -H "Content-Type: application/json" \
  -d '{"commit": true, "limit": 0, "force": true}'
```

### 本地 cleaned JSON 导入

适合你已经用爬虫生成 cleaned JSON，只需要导入数据库的场景。

```bash
curl -X POST http://localhost:8001/api/v1/admin/data-updates/rocom/import-local \
  -H "Content-Type: application/json" \
  -d '{"commit": false, "cleaned_dir": "../data/rocom/cleaned"}'
```

确认后提交：

```bash
curl -X POST http://localhost:8001/api/v1/admin/data-updates/rocom/import-local \
  -H "Content-Type: application/json" \
  -d '{"commit": true, "cleaned_dir": "../data/rocom/cleaned", "data_version": "rocom_bwiki_20260516"}'
```

## CLI 数据管线

爬取并清洗：

```bash
python -m app.data_pipeline.rocom.scraper \
  --output ../data/rocom/raw/sprites_raw.json \
  --clean-output-dir ../data/rocom/cleaned
```

Dry-run 导入数据库：

```bash
python -m app.data_pipeline.rocom.importer --cleaned-dir ../data/rocom/cleaned
```

确认后提交：

```bash
python -m app.data_pipeline.rocom.importer --cleaned-dir ../data/rocom/cleaned --commit
```

默认不下载图片；需要图片时显式追加 `--with-images`。数据库、raw/cleaned JSON、图片和 `.env` 不应提交到 GitHub。

## 数据目录约定

本项目默认使用与 `backend/` 同级的 `data/` 目录作为本地运行数据目录：

```text
project-root/
├── backend/
└── data/
    ├── app.db
    └── rocom/
```

`app/core/config.py` 会按 `backend/` 目录解析相对路径，避免从不同目录启动后写到错误位置。

## 2026-05-21 进度补充

当前后端已经完成手动输入 MVP 的主要闭环：己方配置、战斗流程、事件日志、状态实例、快照、实时面板估计、rocom 数据管线和管理接口均已具备。后续又补齐了 Observation API、实时估计 evidence、普通攻击最小伤害公式和 RuleResolver 雏形。

后续重点不是继续扩接口数量，而是补齐正式规则数据和真实计算：

1. 补充 `effect_definition` 状态定义数据，并提供 dry-run 导入能力。
2. 扩展 RuleResolver：接入技能规则分支 DSL、天气/状态 modifier、减伤和特殊公式。
3. 实现状态自动结算与星陨等特殊伤害。
4. 完善实时估计 evidence 查询与前端证据链展示。
5. 接入状态/天气/速度反推，未知因素只写 unknown factors。
6. 实现事件重放重算。

空库初始化建议保持三步：

```text
Alembic 建表
  ↓
启动自检查写入/修正 30 种性格与默认技能“聚能”；状态定义通过后续导入器 dry-run/commit
  ↓
rocom 数据管线导入精灵、技能、技能池和属性克制
```

普通后端启动默认不应远程爬取或大规模写库；当前仅允许幂等补齐 30 种性格，状态定义和 rocom 静态规则仍建议走受控 dry-run 导入。
