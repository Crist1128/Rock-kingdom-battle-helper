# S5/analysis.47 执行差异与副本验证

## 本轮范围

当前仍为第 5 / 8 阶段。本轮修复关联作废和历史输入污染，并提前建立第 6 阶段所需的数据库副本验证入口。副本仅试写基础标量并验证回滚，机制候选只封存于临时目录，没有激活或接管正式结算。

候选仍有 869 条定义、756 个分支、674 个形态绑定。698 完整、67 部分、104 待办，完整建模占 80.3%。本轮没有增加机制覆盖数，全部定义和分支与 analysis.46 完全相同。171 条定义仍含未完成内容，其清单沿用 [analysis.46 审计](S5机制覆盖审计_analysis.46.md)。

## 规则包验证

- 新版本包含最低引擎版本 0.1.0 和全部 61 项实际使用的能力依赖。
- 包内 10 个手写预期用例覆盖吹火成功与打断、阳火增辉击败成功/失败/未知、偏振系别匹配/不匹配/未知、营养液泡普通增益及不匹配结果。预期不从规划器输出反向生成。
- 编译时执行所有向量，预期不符直接拒绝。旧版 analysis.46 内容保持不变。
- 这些是代表性的候选验收，不代表全部 869 条定义均经游戏实测。
- 本版 fingerprint 为 `71a4e0d306ca76131ce24ac9cd085c1ea4630cf648dda2d61dc79f52816a7152`。

## 已修复的正式路径问题

- 作废和同步作废原事件的修正操作，沿显式 action_event_id、自动返场来源、引电/光合来源、攻击后触发来源及父事件结算摘要，级联标记派生事件。支持多父和多级依赖，保留载荷、明细与快照。审计事件记录 dependent_event_ids。
- 不按同名技能或相邻时间推断关联。corrected_event_id 只用于审计，替代事件独立有效。独立手动补录不随同名原行动作废。
- 时间线、估计重建和运行时重放统一排除失效来源。旧库仅标记根事件时，兼容性过滤不伪造新历史。缺失或跨对局来源不能参与重放。
- 历史预演只能使用保存的 rule_input 和事件自身事实。缺少冻结输入时返回明确原因，不能借当前槽、能量、场上状态或静态基础值回填。手动记录不受阻断。
- 作废仍不自动触发整场重放，状态恢复沿用独立 replay-from 接口。现有回放不重新执行全部自动副作用，这一限制保留。

## 副本 dry-run 结果

来源库只读访问，SQLite 在线备份纳入已提交 WAL。临时副本在退出时清理，不保留包含个人对局的额外副本。没有新增正式数据库表。

| 检查项 | 本机结果 |
| --- | --- |
| 引用校验 | 无错误 |
| 基础字段差异 | 75 条定义、75 个字段 |
| 分类差异 | 57 条，旧库 status、候选 defense |
| 威力差异 | 15 条 |
| 能耗差异 | 3 条 |
| 副本试写与回滚 | 75 个字段逐项验证写入后回滚，基线一致 |
| 候选临时封存 | 重复输入幂等，未激活 |
| 旧 JSON 存在 | 609 条技能含非空旧规则字段，不能据此认定全部冲突或批量删除 |

### 本批明确追到的正式适配器

以下仅表示找到共用描述匹配与正式入口，共 11 条。其余 858 条在本批报告中标记为 unassessed，不能解释为尚未实现。匹配到适配器也不等于逐分支结算对照完成。

| 定义 | 类型 | 对照入口 |
| --- | --- | --- |
| 焚烧烙印 | skill | `group_skill_service.complete` |
| 阳火增辉 | skill | `battle_service._apply_executable_skill_runtime_hooks` |
| 毒雾 | skill | `group_skill_service.complete` |
| 落井下毒 | skill | `group_skill_service.complete` |
| 二律背反 | skill | `group_skill_service.complete` |
| 许愿池 | skill | `group_skill_service.complete` |
| 保守派 | trait | `passive_stat_service.capture` |
| 囤积 | trait | `passive_stat_service.capture` |
| 悲悯 | trait | `passive_stat_service.capture` |
| 悼亡 | trait | `passive_stat_service.capture` |
| 宇宙之眼 | trait | `passive_stat_service.capture` |

### 18 条数值差异

以下比较的是本机旧库与已保存 BWIKI 候选资料。尚未确认所有差异的赛季时效，暂不覆盖正式库，也不按候选值改写旧对局。

| 技能 | 字段 | 旧库 | 候选 |
| --- | --- | --- | --- |
| 蓄能轰击 | base_power | 130 | 120 |
| 甜蜜陷阱 | base_power | 50 | 60 |
| 流星火雨 | base_power | 75 | 85 |
| 透镜实验 | base_power | 115 | 100 |
| 轴承支撑 | base_energy_cost | 3 | 6 |
| 微型斥候 | base_power | 75 | 85 |
| 雪原狩猎 | base_power | 80 | 85 |
| 超导 | base_power | 95 | 90 |
| 远程访问 | base_energy_cost | 2 | 1 |
| 通电 | base_power | 75 | 85 |
| 过敏原 | base_power | 35 | 40 |
| 草虫冲击 | base_power | 80 | 75 |
| 破防 | base_energy_cost | 2 | 1 |
| 蹦跶 | base_power | 110 | 95 |
| 撕咬 | base_power | 30 | 20 |
| 趁火打劫 | base_power | 35 | 40 |
| 下注 | base_power | 85 | 75 |
| 四维降解 | base_power | 100 | 110 |

### 57 条分类差异

这些差异涉及旧库将防御技能归入状态类的存储方式。正式切换前需要统一分类适配和应对、防御、打断的边界，不能仅凭字段不同直接更新。

防御、防反、血气、无畏之心、有效预防、嗜痛、吓退、蛋壳、酶浓度调整、蜡质膜、纤维化、外附传播、火焰护盾、淬火、暖气、泡沫幻影、水泡盾、水环、潮汐、镜像反射、点亮、能量守恒、相位移动、刺盾、硬化、壁垒、遁地、淤泥表皮、不动如山、冰天雪地、冰墙、冰蛋壳、雪替身、热桥、龙血、守护咒、集中、电磁偏转、不可接触、溶解、毒肽、掩护、虫结阵、硬门、听桥、防御反击、风墙、羽翼庇护、无风、捧杀、委屈、报复、虚化、等价交换、虚假破产、冥想、引力偏转。

## 复现命令

在 backend 目录执行下面的命令。生成新文件时更换版本号和输出名，已存在的同版本异内容会被拒绝。候选生成只写指定输出文件，不写正式数据库。

```powershell
python -m app.data_pipeline.rocom.season_rules --raw ../data/rocom/raw/mechanisms-20261223-114801 --database ../data/app.db --reviewed rules/seasons/S5/reviewed.json --season S5 --version analysis.47 --acceptance rules/seasons/S5/acceptance.json --output ../data/rocom/cleaned/season-rules/S5/analysis.47.json
python -m app.services.rule_trial_service ../data/rocom/cleaned/season-rules/S5/analysis.47.json --database ../data/app.db
```

追加 `--output 新报告.json` 可保存逐条差异。报告文件必须尚不存在，不覆盖旧报告。完整本机报告位于 data/rocom/cleaned/season-rules/S5/trial-analysis.47.json，未提交仓库。

## 接续顺序

本轮回归通过后端全量 852 项及 Ruff，前端 55 项、typecheck 和 build。仍有 14 条既有 Alembic 弃用警告及 Browserslist 数据过期提示，未新增游戏实测。

1. 第 5 阶段继续逐组核对正式结算与候选，先解决 57 条分类差异的兼容方式，再验证 18 条数值差异的来源和赛季。
2. 第 6 阶段在现有副本入口基础上，补机制执行后的状态、资源、成长、快照和作废的双向对照。当前工具仅完成基础字段试写与候选封存验证。
3. 第 7 阶段分组切换并保留回退，不能新旧同时发放效果。
4. 第 8 阶段完整前端与数据包分发，仍包括奉献五类、踏雷逐攻击槽随机、借用结果及选择分支的输入联调。

本轮未新增必须立即由用户决定的游戏机制口径。数值来源有歧义的条目会在正式采用前提交审核。
