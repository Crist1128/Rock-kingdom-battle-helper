# S5/analysis.71 机制覆盖审计

## 本批实现

- `TurnSettlementService.tick_timed_effects` 统一递减非天气限时状态。每个实际回合末只递减一次，额外回合末效果重复不会改变持续时间。
- 聒噪的攻击技能能耗 +2 已完成正式集成回归。状态技能成功使用后，敌方物理和魔法攻击技能费用增加 2，防御和状态技能保持原费用，持续 3 个实际回合。
- 费用预览和实际运行时扣能读取同一 `BattleEffectInstance` 快照。未知或被打断的技能使用不会施加效果。
- 期限变化写入 `EffectChangeEvent` 的 `duration_tick` / `duration_expire`。回放、重复回放以及来源事件作废后的重放均保持一致，不重复施加效果。

## 未改动与边界

- 天气继续由 `tick_weather` 单独处理，避免天气替换规则与普通限时状态混用。
- 没有猜测泛音列或随机局内结果的其它效果。规则包中的纯预演 `status_timed_cost` 继续保留，待正式规则包导入阶段做副本对照。
- 未修改数据库结构、未写入正式 `data/app.db`、未提交 Git。

## 验证

- `python -m pytest app/tests/test_timed_skill_cost.py app/tests/test_core_default_skill.py -q`：125 passed。
- `python -m pytest -q`：1356 passed，15 项既有 Alembic `path_separator` 弃用警告。
- `python -m ruff check app`：通过。
- `git diff --check`：通过。
- 变更文件 UTF-8 / mojibake 扫描：通过。

## 阶段与接续

当前仍为第 5 / 8 阶段。下一步继续检查已有结构化规则的正式预览、执行、状态快照和作废回放是否闭环。完成第 5 阶段后，在数据库副本进入第 6 阶段规则包隔离试导入。
