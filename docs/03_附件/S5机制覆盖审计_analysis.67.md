# S5/analysis.67 机制覆盖与接续审计

## 本批范围

本批继续第 5 / 8 阶段，重点是已确认的本回合成长、历史证据有效性和鼓气/全神贯注时序。没有把候选规则数量当作正式执行覆盖，也没有修改正式数据库。

## 已完成

### 1. 银头寸与储备金

- `turn_growth` 统一解析“每消耗 1 点能量”和“每使用 1 次聚能”的完整描述。
- 百分比作为规则参数转换为 10% 层，不接受 0、非整十、重复触发或附加未确认语义。
- 正式服务根据本回合实际资源变化和成功聚能完成事实发放，仍允许双向光速在回合末重复触发。
- 清洗器复用同一解析器，不再硬编码 10% / 50% 业务值。

### 2. 历史来源和重放

- 回合末成长、上一回合系别、队伍历史和打断冷却均通过 `EventDependencies` 排除作废、删除及缺失父来源的事件。
- 证据必须发生在当前结算事件之前，并遵守同回合 `action_order` 或创建时间。
- 全神贯注遇到 `skill_completion=unknown` 时保持未知。实际伤害补录完成同一行动后，计数只增加一次。
- 历史重放只应用已记录的状态变化，不按当前特性描述重新发放成长。

### 3. 鼓气时序

鼓气继续由统一 `after_use` 入口执行，攻击快照在 after_use 之前冻结。新增测试验证直接伤害、先记技能再补录伤害、连击末段和重放均不会把本次 after_use 双攻/双防反向带入本次伤害。

## 修改文件

- `backend/app/battle_engine/trait_growth.py`
- `backend/app/data_pipeline/rocom/season_extended.py`
- `backend/app/services/trait_service.py`
- `backend/app/services/passive_stat_service.py`
- `backend/app/tests/test_trait_history.py`
- `PROJECT_STATUS.md`
- `backend/PROJECT_PROGRESS_UPDATE.md`

## 验证

- `python -m pytest -q`：1277 passed，15 项既有 Alembic `path_separator` 弃用警告。
- `python -m pytest app/tests/test_trait_history.py app/tests/test_passive_stats.py -q`：49 passed。
- `python -m ruff check app`：通过。

## 未完成和下一步

折射实际触发时点与持续期限仍需人工口径。借用、复写、取念、踏雷等随机局内技能继续只接受手动确认。体重、速度差、防御差和生命比例公式仍保留接口。下一步继续核对已确认机制的正式消费者和旧新规则重复执行，再进入第 6 阶段隔离数据包试导入。
