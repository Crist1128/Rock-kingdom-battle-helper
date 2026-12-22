# 洛克王国 BWIKI 数据更新模块

本模块用于把 BWIKI 精灵数据接入后端数据库。当前版本已调整为 **raw JSON → cleaned JSON → 数据库导入**，不再生成或依赖 `sprites.csv`、`skills.csv`、`urls.csv` 作为正式流程。默认数据目录使用项目根目录下与 `backend/` 同级的 `data/`。

## 在线同步与头像

从设置页发起在线更新。全量模式会重抓 rocom 图鉴与技能详情，按编号和详情页名称与 [NRC 精灵列表](https://wiki.biligame.com/nrc/精灵列表) 一一匹配。现有记录保留 rocom 身份和技能池，头像、属性、特性和六维使用 NRC。仅在 NRC 出现的形态以及旧站空技能池从 NRC 详情页补抓。进化链独立维护。

头像会自动校验 PNG 格式与 128×128 尺寸，保存在 `raw/images/nrc_avatars/`。全量模式强制刷新，增量模式复用已校验的文件。设置页的额外图片选项控制技能等其他图标。复制本地 cleaned 数据包时需要一并复制头像目录。

全量写库要求不限条数。先以 `commit=false` 检查导入摘要，再提交。数据库事务回滚不撤销抓取的缓存。缺失映射、重复身份、头像失败或空技能池会阻止全量提交。全量导入重建 BWIKI 技能关联，软删除不在图鉴中的静态记录。单独运行 `scraper.py` 只用于 rocom 原始详情调试，不能替代双来源同步。

## 推荐架构

MVP 阶段建议采用：

1. **主动更新接口**：由管理员手动触发，适合版本更新、数据修正后执行。
2. **可选被动更新**：通过环境变量开启服务启动时自动触发一次更新，但默认关闭。
3. **不把爬虫暴露为普通业务接口**：爬虫会访问外部站点、耗时较长、失败概率比普通查询接口高，应归类为管理/运维能力。

## 数据落盘位置

默认使用你项目里已经存在的、与 `backend/` 同级的 `data/` 目录：

```text
project-root/
├── backend/
└── data/
    ├── app.db
    └── rocom/
        ├── raw/
        │   ├── sprites_raw.json
        │   ├── skills_raw.json
        │   └── image_urls.json
        └── cleaned/
            ├── elves.json
            ├── skills.json
            ├── elf_learnable_skills.json
            └── type_effectiveness_rules.json
```

实现上通过 `app/core/config.py` 按代码位置解析路径，不再依赖当前命令从哪个目录启动。`DATABASE_URL=sqlite:///../data/app.db` 和 `ROCOM_DATA_DIR=../data/rocom` 这类相对路径会按 `backend/` 目录解析。

如需换目录，可在 `backend/.env` 里覆盖：

```env
DATABASE_URL=sqlite:///../data/app.db
ROCOM_DATA_DIR=../data/rocom
```

## 文件说明

| 文件 | 作用 |
|---|---|
| `scraper.py` | 爬取 BWIKI，输出 `sprites_raw.json`、`skills_raw.json` 和 `image_urls.json`。默认不下载图片。 |
| `cleaner.py` | 从 raw JSON 清洗出 `elves.json`、`skills.json`、`elf_learnable_skills.json`、`type_effectiveness_rules.json`。技能图鉴详情会优先覆盖精灵详情页中的同名技能。 |
| `importer.py` | 把 cleaned JSON 或 raw JSON 导入数据库；默认 dry-run。 |
| `candymo_api_source.py` | 抓取 Candymo 精灵、技能和性格基础目录。 |
| `candymo_pet_stat_source.py` | 并发抓取 Candymo 全量 PVP 培养统计，支持进度回调和失败重试。 |
| `candymo_pet_usage_cleaner.py` | 将 Candymo 赛季榜单按 NRC 来源身份映射到旧 `elf_id`，生成技能、性格、血脉、天分和进化链 cleaned 包。 |

历史 CSV 入口在 `cleaner.py` / `importer.py` 中保留，仅用于兼容旧数据，不作为新流程使用。

新版爬虫同时读取精灵图鉴和技能图鉴。精灵详情页中的技能用于生成
`elf_learnable_skill` 关系；技能图鉴详情页用于生成权威 `skill_definition`，
因此版本更新后技能威力、耗能和描述调整以 `skills_raw.json` 为准。BWIKI 威力字段为数字时会
清洗为 `base_power: int`；`-`、空值或无威力状态技会保留为 `null`，避免把无威力技能伪装成
0 威力伤害技能。

重新导入 cleaned JSON 时，`skill_definition` 是运行时主来源；如果数据库里已有结构化
`effect_operations_json`，而 cleaned 基线只提供空值或 `unparsed` 占位，导入器会保留数据库中的
结构化操作，避免覆盖星陨等人工整理规则。新的结构化 cleaned 规则仍会正常写入数据库。

如果 BWIKI 详情页暂时缺少六维种族值，cleaner 会在 `import_summary.json` 中输出 warning。
正式导入时，importer 不会用这些缺六维记录覆盖现有 `elf_definition`；全量刷新可学习技能关系时也会保留这些精灵旧有的 BWIKI
技能关系。这样可以避免线上空页把实时面板反推依赖的种族值污染成 0。当前版本中这类需要保留旧数据的记录应在导入摘要里体现为
`elves_skipped_incomplete` 和 `incomplete_elf_links_preserved`。

## 主动接口

接口位置：

```text
POST /api/v1/admin/data-updates/rocom/sync
GET  /api/v1/admin/data-updates/rocom/jobs/{job_id}
GET  /api/v1/admin/data-updates/rocom/jobs
```

默认请求不会提交数据库事务，属于 dry-run：

```json
{
  "commit": false,
  "force": false,
  "limit": 0,
  "delay": 1.5,
  "with_images": false,
  "data_version": null,
  "write_artifacts": true,
  "refresh_static": false
}
```

确认要写库时：

```json
{
  "commit": true,
  "force": true,
  "limit": 0,
  "delay": 1.5,
  "with_images": false,
  "data_version": "rocom_bwiki_20260609",
  "write_artifacts": true,
  "refresh_static": true
}
```

参数含义：

- `refresh_static=true`：按全量刷新处理 rocom 静态数据。导入前会重建 BWIKI
  `elf_learnable_skill` 关系；导入后会把本次数据集中已经不存在的 rocom 精灵、技能和属性克制规则软删除。
- 远程同步任务会向任务状态写入 `progress`：包括 `fetch_sprite_list`、`scrape_sprites`、`fetch_skill_list`、
  `scrape_skills`、`scrape_complete`、`clean`、`import`、`complete`、`failed` 等阶段；前端设置页用该字段展示进度条。
- 安全限制：`commit=true`、`refresh_static=true` 且 `limit>0` 的远程同步会被拒绝，避免局部爬取结果触发全量刷新软删除。
- 当前 BWIKI 精灵图鉴列表优先解析 `.dex-pet-card` 布局，旧版 `<a><span>NO.xxx</span></a>` 布局作为 fallback。
  `.dex-pet-card` 中的阶段、属性、形态类型、主形态标记和进化角色会保存在 cleaned `forms_json.dex_metadata`，不新增数据库列。
- 前端一键导入提供两种模式：
  - `full`：全量刷新，等价于 `refresh_static=true`，适合完整 cleaned 数据集。
  - `new_only`：远程同步时先检查本地缺失的新增精灵，只抓取这些新增精灵并增量导入，不软删除旧数据。

如果配置了 `ADMIN_UPDATE_TOKEN`，请求需要带：

```text
X-Admin-Token: <你的 token>
```

## Candymo 赛季培养数据

在线抓取前请设置环境变量 `CANDYMO_API_KEY`，也可在 Git 忽略的 `backend/.env.candymo`
中填写 `CANDYMO_API_KEY=你的密钥`。环境变量优先，离线清洗和导入无需密钥。

Candymo 培养统计与稳定精灵资料分开维护。推荐先准备 Candymo raw 文件，再执行清洗和
dry-run。清洗会保留全部 674 个游戏编号，PVP 榜单为空的精灵不会用空值覆盖数据库里的
旧预设；提交时会拒绝任何精灵身份、技能或性格映射警告。

```bash
cd backend
python -m app.data_pipeline.rocom.candymo_api_source \
  --output ../data/rocom/raw/candymo_pets_raw.json
python -m app.data_pipeline.rocom.candymo_pet_stat_source \
  --catalog ../data/rocom/raw/candymo_pets_raw.json \
  --nrc-details ../data/rocom/raw/nrc_mediawiki_details_raw.json \
  --output ../data/rocom/raw/candymo_pvp_stats_raw.json \
  --workers 4
python -m app.data_pipeline.rocom.candymo_pet_usage_cleaner
python -m app.data_pipeline.nrc_pet_usage.importer \
  --cleaned-dir ../data/rocom/cleaned_candymo_pet_usage
python -m app.data_pipeline.nrc_pet_usage.importer \
  --cleaned-dir ../data/rocom/cleaned_candymo_pet_usage \
  --commit
```

Candymo PVP 统计的常用技能取前四、性格取前三并将第一名标记为默认、血脉取前三、
天分取前三且统一按 10 点写入。进化链由 NRC 详情页的进化链键和 Candymo 的父级编号
组合生成，来源标记为 `api_candymo_pet_usage`，可以按来源独立刷新或回滚。

## 被动更新

默认关闭。需要时在 `.env` 中开启：

```env
ROCOM_AUTO_UPDATE_ON_STARTUP=false
ROCOM_AUTO_UPDATE_COMMIT=false
ROCOM_AUTO_UPDATE_FORCE=false
ROCOM_AUTO_UPDATE_LIMIT=0
ROCOM_AUTO_UPDATE_WITH_IMAGES=false
ROCOM_UPDATE_DELAY=1.5
```

建议 MVP 阶段保持 `ROCOM_AUTO_UPDATE_ON_STARTUP=false`，避免每次启动都访问外部站点和改动数据库。上线后可以用 GitHub Actions、crontab、后台 worker 或调度服务定期调用主动接口。

## CLI 用法

爬取并清洗：

```bash
cd backend
python -m app.data_pipeline.rocom.scraper \
  --output ../data/rocom/raw/sprites_raw.json \
  --clean-output-dir ../data/rocom/cleaned
```

只清洗 raw JSON：

```bash
python -m app.data_pipeline.rocom.cleaner \
  --raw-json ../data/rocom/raw/sprites_raw.json \
  --skills-raw-json ../data/rocom/raw/skills_raw.json \
  --image-urls-json ../data/rocom/raw/image_urls.json \
  --output-dir ../data/rocom/cleaned
```

导入数据库，先 dry-run：

```bash
python -m app.data_pipeline.rocom.importer \
  --cleaned-dir ../data/rocom/cleaned \
  --refresh-static
```

确认后提交：

```bash
python -m app.data_pipeline.rocom.importer \
  --cleaned-dir ../data/rocom/cleaned \
  --refresh-static \
  --commit
```

版本更新时建议使用独立目录先全量重爬、审阅、dry-run，再提交：

```bash
python -m app.data_pipeline.rocom.scraper \
  --force \
  --delay 1.5 \
  --output ../data/rocom/raw_20260609/sprites_raw.json \
  --clean-output-dir ../data/rocom/cleaned_20260609 \
  --data-version rocom_bwiki_20260609

python -m app.data_pipeline.rocom.importer \
  --cleaned-dir ../data/rocom/cleaned_20260609 \
  --refresh-static

python -m app.data_pipeline.rocom.importer \
  --cleaned-dir ../data/rocom/cleaned_20260609 \
  --refresh-static \
  --commit
```

提交写库前应先备份 `data/app.db`，如果 SQLite 处于 WAL 模式，还要一并备份
`data/app.db-wal` 和 `data/app.db-shm`。如需回收 SQLite 文件体积，可在确认服务停止、备份完成后执行 `VACUUM`。

## 图片策略

MVP 阶段默认不下载图片，只记录远程 URL 到 `image_urls.json`。如需要下载：

```bash
python -m app.data_pipeline.rocom.scraper --with-images
```

下载目录位于 `data/rocom/raw/images/`，已通过 `.gitignore` 排除。

## 准备页敌方头像识别（离线初版）

`avatar_recognizer.py` 用于离线验证对战准备页敌方 6 个头像的模板匹配。它只读取截图和 `data/rocom/recognition/elf_icons_128/` 下的本地头像素材，输出 Top N 候选和可选标注图，不写数据库、不修改战斗阵容。

```bash
cd backend
python -m app.data_pipeline.rocom.avatar_recognizer \
  --image ../战斗准备测试照片.png \
  --icons-dir ../data/rocom/recognition/elf_icons_128 \
  --top-k 5 \
  --output-json ../data/rocom/recognition/debug/enemy_recognition_result.json \
  --annotated-output ../data/rocom/recognition/debug/enemy_recognition_top1.png \
  --debug-crop-dir ../data/rocom/recognition/debug/enemy_crops
```

默认头像框以 1150x643 测试截图为参考尺寸等比缩放。如果后续 UI 尺寸或截图来源变化，可用 `--boxes-json` 传入自定义头像框。当前版本仍属于低置信度初版，匹配分数由分块颜色直方图、全局颜色直方图、像素距离和感知哈希组合而来；纯头像相似度仍可能被颜色相近的精灵干扰，应先作为候选推荐给人工确认。


## Git 注意事项

数据库、爬虫 raw/cleaned 产物、图片和 `.env` 不应提交。已在 `.gitignore` 中加入：

```text
data/
*.db
*.sqlite*
*.db-wal
*.db-shm
**/data/rocom/raw/
**/data/rocom/cleaned/
**/data/rocom/images/
.env
.env.*
```
