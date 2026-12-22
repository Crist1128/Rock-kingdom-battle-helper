# NRC 赛季培养数据管线

> 2026-12-22 更新。日常分发使用[离线数据包](离线数据包.md)。维护时按 [Candymo 赛季培养流程](../../backend/app/data_pipeline/rocom/README.md#candymo-赛季培养数据)抓取榜单，进化链结合 NRC 详情和 Candymo 父级编号。以下 NRC PetUsage 直连流程保留用于调试，曾出现大量 HTTP 429，不作为当前全量更新入口。

## NRC 调试管线

`backend/app/data_pipeline/nrc_pet_usage/` 单独维护会随赛季变化的推荐培养数据，不与稳定的精灵基础资料抓取混在一起。数据链路为：

```text
NRC 精灵列表 → 详情页与 PetUsage 接口 → raw JSON → cleaned JSON → dry-run → SQLite
```

目前清洗字段包括 PVP 常用技能前四、PVP 攻击技能前四、性格前三、血脉前三、天分前三项（每项资质 10）和详情页进化链。攻击榜会从完整技能排名中跳过状态、防御技能，仅保留 `physical` / `magic` 技能，并保持使用率顺序。性格名及正负属性方向取自 NRC 性格页，并按现有 30 组属性修正映射到 `NatureDefinition`。排名第一的性格标为默认，其余两项作为热门性格展示。

## NRC 调试命令

从 `backend/` 目录运行：

```powershell
python -m app.data_pipeline.nrc_pet_usage.scraper --delay 1.0 --output ../data/rocom/raw/nrc_pet_usage_raw.json --cleaned-dir ../data/rocom/cleaned_nrc_pet_usage
python -m app.data_pipeline.nrc_pet_usage.importer --cleaned-dir ../data/rocom/cleaned_nrc_pet_usage
python -m app.data_pipeline.nrc_pet_usage.importer --cleaned-dir ../data/rocom/cleaned_nrc_pet_usage --commit
```

第二条只做 dry-run 并回滚。提交命令会拒绝有失败精灵的批次。抓取会复用同一 `identity_key` 的成功记录，失败项可再次执行爬虫续跑。

## 当前抓取状态与风险

2026-12-22 Candymo PVP 接口已成功读取 674 条记录，其中 640 条有培养榜单，34 条没有 PVP 数据。清洗结果包含 640 条、共 2,560 条攻击技能推荐，技能映射错误为 0。攻击榜单单独保存为 `recommended_attack_skills`，不会把状态技能误当成敌方攻击威胁。当前数据库已经提交该批次攻击榜，后续赛季更新仍应先执行 dry-run。

导入摘要必须检查 `source_total`、`source_success`、`source_failed`、`missing_elf`、`ambiguous`、`missing_nature` 和未匹配进化阶段。只要列表项未完整处理，或存在身份/性格映射冲突，就不应提交。

## 全量基础资料的批量读取

详情页的稳定基础字段可以使用 `rocom/mediawiki_batch_source.py` 批量读取 MediaWiki
`action=query` 接口。该模块一次请求多个页面，遇到边缘防护的 567 响应会自动拆分，
单页仍被拦截时回退到 `action=raw`。它输出原始 wikitext 和模板字段，不读取 PetUsage
培养榜单，因此不会绕过或替代培养接口的访问限制。

```powershell
python -m app.data_pipeline.rocom.mediawiki_batch_source --batch-size 10 --delay 0.1
```

全量结果写入 `data/rocom/raw/nrc_mediawiki_details_raw.json`。该文件属于 raw 缓存，
后续应由清洗器提取稳定的编号、六维、头像和进化字段后再进入 dry-run 和导入流程。
