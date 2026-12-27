# S5/analysis.68 机制覆盖审计

## 本批完成

- 新增 `backend/app/battle_engine/profile_operations.py`，统一转换入场选择表的状态、资源和生命周期单位。
- 新增 `backend/app/services/trait_profile_service.py`，接入稀兽花宝的确定血脉分支。
- `trait_service.enter` 在统一入场事务中调用选择表适配器，未改变既有特性触发顺序。
- 工作台和伤害预览在稀兽花宝入场结果缺失时返回未知因素，避免按零加成污染公式。
- 规则试导入能力识别稀兽花宝已具备正式消费者。
- 新增 `test_trait_profile_service.py`，覆盖确定分支、免疫、资源、重放、重复入场、作废来源、软删除定义和不支持数值。

## 明确未接入

- 契约的形状和游戏的本质仍是随机局内选择，系统不猜测点数或球型。
- 柔软咕噜球的随机结果虽然已确认组合关系，仍需要局内确认入口和正式光环消费者。
- 威胁特性（预警、先知、哨兵）的候选流程已有，正式事务还未接入。
- 折射触发时点、体重/速度差公式和其它随机技能继续保持未知。

## 验证

- `python -m pytest app/tests/test_trait_profile_service.py app/tests/test_trait_profiles.py app/tests/test_trait_history.py -q`：77 passed。
- `python -m pytest -q`：1307 passed，15 项既有 Alembic `path_separator` 弃用警告。
- `python -m ruff check app`：通过。
- `scan_text_mojibake.py`：本批相关文件无编码或乱码问题。
- `git diff --check`：通过。

未写入正式 `data/app.db`，未提交 Git。下一批优先继续威胁特性正式事务，再处理随机局内确认消费者，随后进入第 6 阶段隔离规则包试导入。
