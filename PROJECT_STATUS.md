# 当前项目状态

更新日期：2026-12-22

## 总体阶段

项目已经从“后端骨架”推进到 **前后端可联调的手动输入 MVP + 实时面板反推主流程阶段**。

当前核心目标是：在保持本地规则库、己方配置、战斗事件和状态快照稳定的基础上，继续巩固“实时面板估计 + 默认配置校验”的新反推方式，并补齐天气/状态公式修正、完整应对/防御结算和速度判断。事件重放后端能力保留，但前端入口暂时隐藏，当前阶段不把重放/复杂修正作为主流程功能。后端 MVP 完成路线已记录在 `docs/03_系统设计/后端MVP完成路线_v0.1.md`。旧候选接口、旧候选 service/schema/model/tests 已清理，`build_candidate` / `calculation_cache` 由 Alembic `0006_drop_legacy_candidate_tables` 删除。2026-07-18 已清理未接入的第三方识图资料；当前准备页敌方头像识别已直接接入本项目自研透明模板库原型，后续仍需继续补充样本、校准阈值并验证稳定性。

## 已完成内容

### 2026-12-22 局内修正我方培养

- 战斗工作台的我方血条下方可点击性格与资质入口，默认编辑上场精灵，也可选场下队友。性格按正向属性分组。已加点资质在草稿中预填 10，未加点项保持 0，支持还原原值与逐项微调。
- 应用到本场后刷新速度和双方理论伤害，保留血量比例、有效形态、技能和状态。应用到全局会展示目标配置与关联配队，确认后同步该己方配置，其他对局不变。
- 迁移 `0012_self_build_source` 保存开局配置 ID。旧对局缺少来源且同精灵有多套配置时，用户须选择同步目标。保留 0010 和 0011 数据包兼容。
- 调整写入 `self_build_change` 事件并绑定快照，支持重放。已记录的伤害和推算证据沿用当时数据。

### 2026-12-22 模块版本、完整性和备份空间

- 迁移到 `0011_package_versions`，按模块登记公共包的版本、赛季、安装时间、来源与策略，兼容 0010 的 v1 归档。旧库没有安装记录时单独显示可核实的来源版本。
- 预览展示数值明细、版本变化、受影响的对局和完整替换的清空名单。可能降级、影响未结束对局、清空预设各有独立确认。没有为单场对局冻结旧规则。
- 完整性检查覆盖数据库引用、图片解码、头像、技能和系别图标、识屏目录。公共包阻止发布缺损资源，个人与自动备份隔离坏图，允许用正常包修复。
- 个人备份与历史显示归档和磁盘空间，支持手选清理与按数量管理自动回滚点。所有清理设置先预览再确认，自动清理默认关闭。

### 2026-12-22 设置页与数据分发

- 空库首页引导进入离线 ZIP 导入，设置页默认展示数据包，连接、桌面读取、归档清理按需展开。收起桌面读取会停止预览轮询。
- 原有爬虫、旧 JSON 导入、技能同步、赛季命令和任务记录移入「连接与管理 → 本机维护工具」，只在打开时加载。调试写入增加确认，后台启动不再执行在线同步。旧维护接口仅限本机，数据包进度仍可用。

### 2026-12-22 离线数据包与备份恢复

- 设置页新增公共 ZIP 整包、单模块导入导出及历史归档，支持拖入、差异预览、进度、确认写入、写入前备份与个人整库恢复。旧 cleaned 初始化保留在高级维护。尚未提供在线发布或下载源。
- 工作台、准备阶段识屏、公共包与初始化计数统一使用 `api_candymo_pet_usage`。旧链保留在个人库，不再参与运行时匹配。当前 227 条新版链覆盖 602 / 674 只精灵，培养预设覆盖 640 只。
- 已用全量公共包在隔离库验证首次导入、重复导入、回滚和再恢复。真实个人备份在隔离库恢复后逐行比对 24 张表一致。详见 [离线数据包说明](docs/02_系统设计/离线数据包.md)。

### 2026-12-22 后端边界与规则扩展基础

- FastAPI 启动初始化迁移到 lifespan，顺序执行数据库结构检查、核心性格/技能补齐和可选 rocom 更新启动。
- 新增 `BattleStateQueryService`，统一批量读取战斗状态所需的精灵、效果、技能槽和敌方估计记录；状态响应格式及现有 API 保持不变。
- 新增伤害计算门面，提供规则解析与公式分发统一入口。独立伤害计算共用解析/分发流程，伤害事件和战斗预览共用公式分发入口。
- 新增技能效果操作扩展注册表，允许新赛季机制用单独处理器承接，未知操作仍明确返回 unsupported。现有内置操作尚未全部迁移到注册表。
- 新增《赛季规则与后端模块化方案 v0.1》，记录规则数据与 Python 机制处理器的边界、版本绑定和回滚要求。赛季包 manifest、包级导入和战斗规则版本绑定仍待实现。
- 新增 Candymo 赛季培养数据管线。已抓取 674 条 PVP 统计，按现有 `elf_id` 完成 674 条身份映射，写入 640 条有效培养预设；常用技能取前四并保存本地技能 ID，性格取前三且第一名为默认，血脉取前三，天分前三统一按 10 点。空榜单的 34 条精灵保留既有预设。进化链独立刷新为 227 条链、602 个阶段，导入包保留 dry-run、映射警告和事务回滚能力。

### 2026-12-21 配置、准备与实战操作优化

- 首页和顶栏按阶段进入准备页或工作台。阵容按战斗 ID 在当前标签页暂存配置 ID、精灵 ID 和首发，开战成功后清除。刷新可恢复，截图和识别候选不保存。
- 准备页固定显示双方人数和首发，支持单槽清空、重复槽位提示及失效配置校验。切换对局后清除上局的事件选择、抽屉和估计目标。
- 搜索支持方向键、回车和 Esc。指定精灵时空搜索优先展示可学习技能，输入关键词后可合并全库技能并标记池外技能。己方配置按分页读取技能名称，覆盖第 500 条以后的技能。
- 工作台显示估计目标的名称和场上状态，支持从场下估计返回场上精灵。换宠、返场、变更形态、结束回合和结束战斗在请求期间互斥，并提示失败原因。

### 2026-12-21 前端质量与战斗工作台优化

- 新增 Vitest + Testing Library 测试入口，覆盖准备阵容草稿恢复/清理和技能搜索键盘交互；搜索组件在缺少浏览器滚动 API 的测试环境中安全运行。
- 将工作台的本回合行动计划与结算面板拆入 `components/battle/TurnPlanningPanels.tsx`，页面保留数据协调职责。
- 工作台保留详细分析布局，删除紧凑实战布局和独立全场伤害矩阵入口。技能卡在“场下伤害”按钮悬停、聚焦或点按时展示对手场下精灵的理论伤害、理论斩杀和可能斩杀。
- 场下伤害预览使用浮层定位，避免被队伍栏、敌方配置栏和页面滚动容器裁剪。技能名仍只负责选择本回合行动，场下预览不会误选技能。
- 工作台移除旧的测试能力卡片和当前对位区重复的回合/阶段提示，保留顶栏的回合控制与状态信息。
- 状态栏常驻双方上场精灵卡片，按阵营和精灵 ID 区分同名精灵。队伍印记单独标注，天气显示在顶部。支持加层、消层、移除以及记录施加方，操作后自动刷新当前和场下理论伤害、速度与事件记录。常用属性状态选择器分为面板阶段、技能与连击，优先展示威力、连击修正，能耗等项目折叠在更多修正中。
- 详细分析布局隐藏六维网格。顶部突出当前对位速度、差值和同优先级下的预计先手。速度详情悬停展开、移出收起，采用更易读的分行数值并高亮速度领先方；键盘焦点和点击仍可访问。全队对比单列，同速、面板缺失或存在未知影响时不直接判先手。
- 手动更换天气会在同一事件中替换同场地同冲突组的旧天气。技能明细显示实际生效的天气倍率。沙暴的地系能耗折扣目前仅作提示，未接入能耗结算。
- 分析布局根据工作台可用宽度调整。达到 672px 时，左侧队伍栏（120–128px）和右侧敌方默认配置跟随滚动，超出高度可独立滚动。更窄时队伍置顶、面板纵向排列。960px 分屏时收起网站导航，可并排查看双方上场精灵。
- 队伍默认展示头像、名称和 HP，展开可查看能量、切换、返场或估算。能量改为数字显示，上场详情另有短进度条。技能名称可选为本回合行动，费用、威力、描述和连击明细收进“技能信息”。修改场下配置时也会隐藏重算中的旧伤害。
- 技能搜索在指定精灵时优先显示可学习技能，输入关键词后合并全库技能并标记“池外技能”，支持交换、借用等临时技能。无精灵时仍直接搜索全库。
- 斩杀按当前估计配置与后端整次行动总伤害判断。绿色表示我方理论斩杀，红色表示敌方斩杀威胁，黄色表示存在未计入因素或置信度不足。仅供参考，不写入事件。
- 敌方默认配置的六项资质支持点击在 0 与 10 间快捷切换，展开“精确选择”可设置 0、7、8、9 或 10；正修资质低于 7 时继续提示配置不满足保存条件。
- 敌方默认配置改为有效变更后防抖自动保存和重算理论伤害，等待期间展示计算状态，失败可重试；移除单独保存按钮和只用于展示的默认六维结果卡。
- 工作台的识屏和语音入口仍仅为待接入提示，不会触发自动识别或写入战斗事件。设置页新增连接、桌面读取、数据维护、任务记录和归档清理的快速导航。
- 技能规则审计复用现有只读 `GET /skills/capability-audit` 与规则库审计页，避免重复实现；本轮未触发在线同步或对正式数据库执行写入。
- 验证：前端 `npm.cmd run typecheck`、`npm.cmd test`（15 项通过）、`npm.cmd run build` 通过；后端规则审计/数据更新聚焦测试 20 项通过，`python -m ruff check app` 通过。

### 2026-12-21 双来源精灵全量更新

- 在线同步按编号与详情页名称绑定 rocom 和 NRC。保留 594 个现行 ID，补入 80 个精灵或形态，软删除 14 条过时记录。674 条有效精灵均使用 NRC 的六维、属性、特性和本地 128×128 PNG，已删除旧爬虫立绘。
- 新增形态与旧站空技能池从 NRC 补抓。此次生成 608 条 BWIKI 技能及 32,893 条可学习关联。原“冰封”按冻结层数回能的人工规则已转给“冷凝”。新技能的复杂机制仍需单独审阅。
- 在线同步和本地导入跳过进化链，已有链表保留，仍可单独同步。识别模板库与展示头像独立。

### 2026-10-13 语音伤害计算首版

- 独立伤害计算器页面新增一次性中文语音/文本入口：识别后全量刷新攻防、技能和公式修正，后续仍可手动微调。
- 后端新增 `/api/v1/damage-calculator/voice-command`，提供本地别名归一、中文数字转换、数据库实体候选匹配、默认性格/资质补齐和只读伤害计算。
- DeepSeek 为可选语义解析器，受 `DEEPSEEK_API_KEY` 控制，只能从本地候选中选取实体；未配置时本地链路可独立工作。
- 当前保留风险：浏览器 SpeechRecognition 兼容性、复杂语音句式和未确认的技能/状态机制仍需继续补充；本功能不写战斗事件、不污染实时估计。

### 后端

- 2026-07-26 新增独立 Rust 桌面捕获 Agent 原型 `tools/capture-agent`：当前可做 Windows Graphics Capture 支持检测、可见窗口枚举和单帧窗口读取探针；`scripts/test_capture_agent.cmd <窗口标题关键词>` 会把状态写入 `data/capture_agent/status.json`，把截图写入 `data/capture_agent/latest_capture.png`，后端 `GET /api/v1/recognition/capture-agent/status` 与设置页“桌面识屏读取测试”卡片可展示最近读取情况。本机验证显示 `Windows Graphics Capture 支持: yes`，可继续进入稳定帧流 PoC。该原型暂不自动识别、不写战斗事件，避免未稳定识屏污染事件流。
- 2026-07-25 为 BWIKI 静态精灵导入补充来源身份幂等字段与迁移：`elf_definition` 新增 `source_pet_id`、`source_name`、`source_form_name`、`source_page_key`、`source_identity_key` 及普通索引；导入器在保留旧 `elf_id` 的前提下，按主键、来源身份键和旧 `forms_json` 兜底匹配旧记录，URL 变化时优先更新旧精灵，来源身份冲突时跳过并返回摘要，避免自动合并破坏已有战斗引用。
- 2026-07-25 设置页数据维护入口改为“首次使用 / 总数据初始化”和“日常维护”两类：普通数据更新按钮直接提交，后端仍保留 dry-run 能力、事务回滚、任务串行锁和导入摘要；BWIKI 在线更新默认改为增量写入，不再把全量刷新作为普通默认项。
- 2026-07-18 清理未接入的第三方识图资料目录，避免后续误以为外部识图路线已被本项目支持；当前仅保留本项目自研头像识别索引、前景聚焦和磁盘缓存等试验性代码/测试改造，工作区相关改动暂不提交。
- 2026-07-19 基于《Codex_敌方精灵头像视觉识别复现说明.md》新增透明模板库头像识别原型：支持截图读取、透明 PNG/ZIP 素材、固定布局裁槽、Alpha 遮罩粗排、Lab 颜色复排、Top2 输出与调试产物导出；已直接接入准备页识别接口作为默认实现。
- 2026-07-19 继续优化透明模板库头像识别：识别器改为进程级缓存，粗筛与精排继续收窄候选集，新增 `comparison/slot_{n}_detail.png` 和 `comparison/slot_{n}_top2.png` 详细抠像对比图，方便人工复核识别效果。
- 2026-07-19 准备页识别接口新增 `include_debug` 参数，默认把整图框选、总览图、每槽裁剪、Top1 抠像/对齐/差异和 Top2 对比图保存到 `data/rocom/recognition/debug_runs/`，响应返回可直接访问的 `debug_artifacts` URL；前端识别结果区已直接展示这些调试图。旧调试目录会由后续请求按 24 小时 TTL 和最多 50 次运行上限清理。
- 2026-07-06 完成项目静态规则同步检查升级：设置页同步入口改为同时检查/同步状态定义与 structured 技能规则，空库/旧库状态检查会提示状态定义缺失或过期；新增“技能使用次数”状态口径，精灵侧 1 层表示下次使用任意技能时等效多使用 1 次并参与能耗与理论总伤害展示；另保留“本技能使用次数增加”承载明确写明本技能永久变化的技能槽修正；事件重放入口暂时从前端隐藏，保留后端接口。
- 2026-07-05 继续落地复杂技能分支第 3 批：新增下一次切换入场继承/回能、多目标资源变化、生命比例互换、按极性转中毒、一回合多次使用技能、离场增加技能使用次数、双方全队萌化层数动态连击等能力；真实换下/返场仍统一走 `switch_elf`，强制切换类技能当前写入结构化提示。
- 已建立 FastAPI 应用入口和 API v1 路由聚合。
- 已建立 SQLAlchemy ORM 模型，覆盖静态规则、己方配置、战斗运行时、实时估计、状态实例、快照和事件日志；旧候选表模型已删除。
- 已建立 Alembic 迁移：
  - `0001_initial_schema.py`
  - `0002_event_correction_resource_mvp.py`
  - `0003_team_presets.py`
  - `0004_enemy_panel_estimates.py`
  - `0005_relax_estimate_evidence_source.py`
  - `0006_drop_legacy_candidate_tables.py`
- 已建立 SQLite PRAGMA 初始化：foreign_keys、WAL、synchronous、busy_timeout。
- 已实现静态规则查询接口：精灵、技能、性格、状态定义；技能接口新增 `GET /skills/review` 审阅队列和 `PUT /skills/{skill_id}/rules` 人工维护入口，可保存明确规则或标记模糊/待确认。
- 已实现己方配置管理接口：创建、查询、更新、技能替换、软删除。
- 已实现配队预设接口：可保存己方 6 配置配队和敌方热门精灵阵容，支持查询、更新和软删除；新增 Alembic 迁移 `0003_team_presets.py`。
- 已实现战斗流程接口：创建、列表、详情、阵容录入、开始、切换、结束、归档、状态查询。
- 已实现事件接口：通用事件、伤害事件、资源事件、时间线、作废、修正；重放接口已可重建实时估计/evidence，并重算基础运行时状态（切换、HP、能量）。
- 已实现状态实例接口：施加、移除、切换清除/保留。
- 已实现状态快照服务。
- 旧敌方候选生成、候选摘要/详情/分页代码和 `/candidates/*` 已从当前代码中删除；主流程只维护实时面板估计。
- 已实现 Observation API：支持伤害值、扣血百分比、技能出现、速度先后手等观测写入实时估计 evidence 和属性约束。
- 已实现普通攻击最小伤害计算、基础状态伤害计算、星陨伤害计算、伤害观测匹配、`RuleResolver` 雏形、`ModifierResolver` 与 `ResponseResolver` 最小闭环。
- 2026-07-04 已补齐动态层数读取的第一批复杂分支：`不可接触` 可按攻击方中毒层数追加减伤，`以毒攻毒` 可按对方中毒层数动态施加魔攻增加层数；传动机制和技能槽位置条件仍暂不接入。
- 2026-07-04 landed the second batch of 10 executable unfinished skill branches: `偷袭`, `倾泻`, `假寐`, `伺机而动`, `冰封`, `冰冻光线`, `冰捆缚`, `冰晶坠`, `冰雹`, `水环`; covered resource changes from effect layers, one-use skill modifier consumption, failed defense-response conditions, and all-skill energy-cost modifiers.
- 2026-07-04 已补齐固定连击 P0 闭环：`hit_rule_json.hit_count` 可自动进入伤害公式和工作台理论伤害预览；手动录入的 `hit_count` 优先于静态规则；连击按单段伤害向下取整后乘段数，伤害事件会用单段×次数写入总伤害、资源扣血和实时估计上下文。
- 设置页已新增项目静态规则同步检查入口：可列出 seed 中待同步的状态定义与已完备技能分支，并由用户选择 dry-run 或确认写库；后端普通启动仍不会自动批量写入静态规则。
- 星陨已按独立公式接入 `DamageCalculator`：触发条件看非幻系攻击技能，伤害按幻系计算克制/抵抗，攻防属性跟随触发技能类别。
- Observation API 的伤害观测上下文已允许通过 payload 指定 `formula_type = status | starfall`；非普通攻击最小公式会先记录 unknown，后续纳入状态/天气新反推规则。
- 阶段 A 已完成：`EffectDefinitionOut` 已扩展完整审阅字段，effect importer 已新增 `--status` 只读状态查询，前端类型和接口文档已同步。
- 阶段 B 已开始：`EffectService.apply_effect` 按 `EffectDefinition.owner_scope` 归一化状态挂载目标，避免星陨、天气等状态被挂错位置。
- 阶段 C 最小闭环已完成：`turns/end` 已接入灼烧、中毒、中毒印记、寄生、冻结阈值和暴风雪施加冻结；伤害事件后已接入星陨；切换入场已接入棘刺。自动结算会生成系统事件、资源变化、必要的状态变化和快照，敌方受击伤害会写入实时估计 evidence。
- 阶段 D 已完成：已新增 `EffectOperationExecutor` 并接入 `skill_use`；后端已提供专用 `POST /battles/{battle_id}/skill-events` 入口，支持 `apply_effect`、`add_layers`、`dynamic_apply_effect`、`remove_effect`、`clear_effects`、`change_weather`、`resource_change`、`multiply_layers` 和 `conditional_branch`。星陨相关技能规则已整理为 `backend/app/seed/starfall_skill_operations_p0.json`，基础技能操作规则已整理为 `backend/app/seed/basic_skill_operations_p0.json`；当前本地库已 commit 星陨技能操作，以及落雨、冬至、力量增效 3 个基础技能操作。
- 阶段 E 已进入最小闭环：`ModifierResolver` 可解析 payload、`defense_skill_id`、历史快照状态中的结构化减伤来源、雨天天气倍率、暴风雪天气识别和力量增效这类基础物攻增益；`ResponseResolver` 可解析应对倍率，并在应对成功未知时只记录 unknown；手动伤害事件已可把 `defense_skill_id` 与 `response_attack_success` / `response_defense_success` / `response_status_success` 写入事件 payload、公式上下文和 observation payload；同回合已记录的防御技能事件会自动成为该防御方下一次受击伤害的防御/应对上下文，默认只自动消费一次；攻击技能自身 `damage_rule_json.response_rule` 已可自动装载，支持应对状态成功时写入 `power_multiplier`；伤害事件新增 `condition_flags`，可承载先后手、目标切换、本次击败等通用条件，并自动推断同回合切换条件；rocom cleaner 可从 raw/cleaned 技能定义中提取稳定的“减伤 X% / 应对目标”、基础天气切换和力量增效规则，正式运行以入库后的 `skill_definition` 为准。规则库已提供技能规则人工维护入口，便于逐条补齐当前数据库技能的应对和延伸效果；2026-06-11 已完成 cleaned 技能前 190 条人工审阅入库，并记录结构缺口。
- 核心默认战斗规则已补齐：后端启动时幂等写入通用技能“聚能”（状态技能、能耗 0、获得 5 能量），阵容录入后的双方精灵初始能量为 10，精灵可学技能查询会虚拟包含该默认技能。
- 技能槽运行时基础已接入：`skill_use` 会确保已确认技能拥有 `BattleSkillSlot`，扣能优先使用 `current_energy_cost` 覆盖值并在事件 payload 回写 `skill_runtime`；`RuleResolver` 会读取 `current_power` 作为伤害威力覆盖。`future_hooks` 仍默认保留为 `reserved`，只有显式标记 `status="executable"` 的简单技能槽费用/威力修正才会执行。
- 战斗状态接口已补充技能槽、性格和理论伤害展示字段：`/battles/{battle_id}/state` 的 `elves` 会返回当前可用性格与有效六维面板来源，`skill_slots` 会返回技能名称、属性、类别、基础威力、有效费用、`power_preview` 和 `damage_preview`。`damage_preview` 由后端复用 `RuleResolver` 与 `DamageCalculator`，按当前真实/估计面板、状态、技能规则、本系、克制抵抗、天气和应对分支等上下文计算理论伤害。敌方技能开局未知；`skill_use` 和已确认技能的伤害事件都会把敌方新技能记录为运行时技能槽，供工作台展示其对我方的理论伤害。
- 战斗状态接口已新增精简速度观察 `speed_preview`：不做速度反推或先手硬判断，只把我方当前上场速度与敌方当前/全队的推定配置、未加速性格 + 速度资质 10、加速性格 + 速度资质 10 做直观对比，并计入当前已结构化的速度 flat 状态修正。
- Observation 伤害 payload 已标准化为 `observation_payload_v1` 并保留旧平铺字段兼容；Observation、手动伤害事件和自动结算伤害现在默认只更新实时估计。
- 已完成“实时面板估计 + 默认配置校验”落地，并补齐阶段 F 解释增强：敌方精灵会创建估计档案，可查询估计、设置默认配置并计算默认展示面板；默认配置按种族值启发式选择性格和生命/主攻/速度资质；Observation 会同步写入受影响属性、unknown factors，并在普通攻击最小公式上下文完整时写入低置信 HP/攻防范围；整数剩余百分比模式已支持反推出可用 HP 区间。evidence 已返回来源事件、快照 ID、公式输入缺项、关键倍率、约束变化、天气/状态 modifier 概览、未收窄原因和冲突摘要；前端默认配置选择直接使用实时约束，并能展示这些解释内容；保存时由后端按当前约束校验完整面板；`EventReplayService` 可从非作废事件流重建实时估计/evidence，并重算切换、HP、能量、最终状态实例和事件后快照链。复杂公式、完整天气/状态规则和自动结算副作用重演尚未接入。
- 已实现 BWIKI 数据管线：爬取、清洗、dry-run、导入；新版本支持当前 BWIKI 精灵/技能页面、技能图鉴权威覆盖、全量刷新和缺六维线上空页保护。
- 已实现管理接口：远程检查、远程同步、本地 cleaned JSON 导入、任务查询。
- 已实现归档战斗物理清理管理接口，支持 dry-run。

### 前端

- 2026-08-08 识屏校准页支持自定义 ROI 框管理：可添加框、编辑显示名称和用途说明、拖动/精确调整坐标、删除当前框；自定义框、内置框删除状态和坐标覆盖按模板保存到浏览器本地，并可通过 JSON 导出备份或重新导入恢复。当前有效校准文件保存在 `识屏调整/`，删除仅影响当前浏览器校准配置，不修改代码模板或后端数据。
- 2026-08-08 新增独立“识屏校准”页 `/capture-calibration`：可连接 capture-agent 实时帧或载入本地截图，按 ROI 模板显示带框预览，支持拖动/数值调整区域、单区放大、恢复默认、浏览器本地保存和 JSON 导出；新增准备阶段敌方六个头像槽位校准模板。该页面只验证坐标和裁剪，不执行 OCR、不写战斗事件。
- 2026-08-08 校准页新增“识别当前头像”手动入口：可将当前实时帧或本地截图提交到准备阶段敌方阵容识别接口，展示六个槽位的 Top1/TopK 候选、识别框和调试图链接；结果仅用于人工校准，不会自动写入战斗事件。
- 2026-08-09 头像识别已接通校准 ROI：在“准备阶段敌方头像槽位”模板下手动识别时，前端会把六个 ROI 从 1280×720 校准坐标换算为上传原图坐标，后端优先按这些框裁剪并继续执行原有透明模板匹配；接口响应标记 `location_method=custom_boxes`，调试红框与校准 ROI 一致。未提交六框时仍回退固定准备页布局，识别结果继续保持候选确认模式且不写战斗事件。
- 已建立 React + TypeScript + Vite 前端。
- 已实现页面：战斗首页、己方配置、准备阶段、战斗工作台、事件日志、规则库、设置/数据管理。
- 已封装主要后端 API。
- 已接入 health 检测、战斗列表、战斗归档、己方配置 CRUD、规则库查询和技能规则人工维护。
- 已接入己方配置页配队管理，可把 6 个已保存配置组合为己方配队，也可录入敌方热门阵容。
- 已接入准备阶段阵容录入、配队快速填充和开始战斗；准备阶段已合并为“提交阵容并进入战斗”单按钮流程，提交阵容时同步初始化敌方实时估计。
- 已接入战斗工作台快捷录入：伤害、资源、状态、切换。
- 战斗工作台已接入 `turns/end`：可从顶部或快捷录入区结束当前回合，刷新状态、时间线与实时估计信息，并展示最近一次自动结算摘要。
- 战斗工作台已接入专用 `skill-events` 录入：可测试已入库 `effect_operations_json` 的状态、天气和资源操作。
- 战斗工作台已接入通用条件标记和技能槽运行时展示：技能/伤害录入可勾选应对成功、先后手、目标本回合切换、本次击败等条件；当前对位面板可显示上场精灵技能槽的运行时费用、威力和冷却，最近技能/伤害反馈会展示 `skill_runtime`、攻击技能应对分支和条件 flags。
- 工作台保留双方各 4 个主技能槽与临时技能预览入口。未知槽合并提示，每次确认敌方使用新技能后自动填入对应运行时技能槽。技能卡突出当前对位目标的理论伤害和生命百分比，其他目标的伤害通过“场下伤害”悬浮预览查看。
- 战斗工作台当前对位卡片已新增可展开的“速度观察”区域，默认折叠，只在展开后显示当前敌方和敌方全队的速度档位对比。
- 已接入实时面板估计、默认配置编辑、默认面板、估计 evidence 解释、实时推导范围、unknown factors、按约束限制默认性格选择、当前对位展示精灵性格、事件作废/通用修正、估计层重放入口和快照详情展示，方便测试普通攻击、状态/星陨、技能结构化操作和应对/防御上下文对实时估计的影响。战斗工作台现在会展示最近技能事件的结构化操作执行结果，estimate evidence 会把天气倍率、能力等级和减伤来源翻译为可读说明。
- 已接入 rocom 数据更新管理入口和归档战斗清理入口；设置页已补充“新用户 / 空库一键初始化”，可检查必要数据、从本地 cleaned 包 dry-run/提交初始化，并复用后台任务进度条。

### 数据

- 本地 cleaned 数据已包含：
  - 精灵：469
  - 技能：496
  - 精灵可学习技能：22188
  - 属性克制规则：113
- 本地数据库已有真实 rocom 静态数据，当前活跃 rocom 精灵/技能已刷新到 `rocom_bwiki_20260609` 版本；数据库中活跃精灵 469 个、技能 497 个（含核心默认技能 1 个）、精灵可学习技能 22387 条、属性克制规则 113 条。线上详情页缺六维的 4 个精灵保留旧版本有效数据和旧 BWIKI 技能关系，避免空页面覆盖面板反推基础数据。
- 30 种性格已拆为正式核心规则，后端启动时会幂等自检查并写入/修正。
- 状态定义已可通过项目 seed 和 effect importer 写入；当前工作库已导入基础状态定义，并通过技能人工审阅、机制补齐和确认印记/蓄力时序机制额外补入属性/速度/技能层数/印记/行动修正状态。
- 技能定义已新增 `raw_description` 原文中文描述字段，rocom 导入会写入 cleaned 的技能图鉴原文；规则库和战斗工作台技能卡优先展示该字段，`manual_review.notes` 仅作为人工审阅备注保留。
- 技能人工审阅已完成 cleaned 全量 496 条；当前工作树只保留正式导入总文件 `backend/app/seed/manual_skill_effect_definitions_all_20260612.json` 和 `backend/app/seed/manual_skill_rule_reviews_all_20260612.json`。早期分批 JSON 归档已在整合后移除以缩减仓库体积，历史批次过程和结构缺口记录在 `docs/03_系统设计/技能规则人工审阅记录_v0.1.md`。

## 当前未完成内容

- 完整真实伤害体系尚未全部实现：当前已有普通攻击最小公式、基础状态伤害、星陨、阶段 C 自动结算、阶段 D 技能效果操作和阶段 E 最小减伤/应对解析；复杂公式分支、天气/状态 modifier、完整应对/防御独立结算仍需补齐。
- 技能逐条审阅已完成，但机制缺口仍需逐类落地：当前已有审阅队列、人工维护入口和 `GET /skills/capability-audit` 能力审计接口，明确规则可写入 `damage_rule_json` / `hit_rule_json` / `effect_operations_json`，模糊技能只标记 `needs_review` / `ambiguous` 和备注，不进入计算链。湿润/光合/攻击/降灵/蓄势/减速/龙噬等已确认印记、萌化记录、萌化印记属性增益加层、基础迸发窗口/记录、蓄力最小状态机和返场后端语义已先落地；后续重点是迸发历史继承、蓄力高级分支、传动/槽位、迅捷、动态威力公式、萌化面板回退、风起先手自动判定、脱离/打断事件流等机制的统一方案；统筹清单见 `docs/03_系统设计/技能机制缺口统筹_v0.1.md`，审计清单见 `docs/03_系统设计/技能规则执行能力审计_v0.1.md`。
- 实时面板估计仍处在第一阶段：已有估计档案、自动默认配置、默认配置展示接口、Observation evidence 写入、阶段 F evidence 解释增强、普通攻击最小公式反向约束、整数 HP 百分比反推、默认配置校验、可选性格约束、前端主面板切换和 `EventReplayService` 最小闭环；复杂公式、完整天气/状态 modifier 规则、速度概率和自动结算副作用重演尚未接入。
- 旧候选空间方案已从业务和代码中删除；后续开发不再新增候选空间落库筛选逻辑。
- 速度先手概率未实现；当前只有基础面板速度观测匹配。
- 事件重放重算已完成最小闭环：`replay-from` 会重建实时估计/evidence，并重算切换、HP、能量、最终状态实例和事件后快照链；自动结算副作用重演仍未实现。
- 实时估计 evidence 已有阶段 F 解释页，可展示事件来源、快照、关键倍率、约束变化、未收窄原因和冲突摘要；后续还需补全复杂技能规则和更多天气/状态 modifier 数值来源。
- 图像识别未进入正式主线；当前已接入透明模板库复现原型，但准确率和样本覆盖仍不足，暂不作为可用能力发布，也不应自动写入战斗事件流。
- 正式 `effect_definition` 状态定义数据仍需继续扩展；项目状态定义和前三批人工属性/速度状态已有 JSON 种子、dry-run 导入器和本地 commit 验证，但不会在普通启动时自动写入。攻击印记、光合印记、萌芽、湿润、蓄电、奉献、传动等机制仍待确认。

## 当前验证情况

最近进度文档记录的验证结果：

- 2026-07-19 透明模板库头像识别本轮验证通过：`python -m pytest -q backend/app/tests/test_avatar_full_library.py backend/app/tests/test_recognition_api.py` 为 `8 passed`，`python -m pytest -q backend/app/tests` 为 `238 passed`，`python -m ruff check backend/app` 通过，`python -m py_compile backend/app/recognition/avatar/full_library.py backend/app/api/v1/endpoints/recognition.py` 通过，README/PROJECT_STATUS 和代码文件的 mojibake 扫描通过；前端 `npm.cmd run typecheck` 通过。
- 2026-07-18 清理第三方识图资料后，头像识别服务聚焦测试 `python -m pytest app/tests/test_avatar_recognition_service.py -q`：`5 passed`；README/PROJECT_STATUS 编码扫描和 `git diff --check` 待本轮最终验证。
- 默认配置校验接入后，后端 Ruff、前端 typecheck/build、相关中文文件 mojibake 扫描和 `git diff --check` 曾通过。
- 前端 `npm.cmd run typecheck` 通过。
- 前端结束回合接入后，`npm.cmd run typecheck` 通过，`BattleWorkbenchPage.tsx` 编码扫描通过。
- 前端 `npm.cmd run build` 通过。
- 后端阶段 D 新增测试 `python -m pytest app/tests/test_effect_operation_executor.py -q`：`9 passed`。
- 后端阶段 E 聚焦测试 `python -m pytest app/tests/test_modifier_resolver.py app/tests/test_rule_resolver.py app/tests/test_rocom_cleaner_defense_rules.py app/tests/test_starfall_damage_calculator.py -q`：`15 passed`。
- rocom cleaned 重新生成与导入已验证：`python -m app.data_pipeline.rocom.cleaner --raw-json ../data/rocom/raw/sprites_raw.json --image-urls-json ../data/rocom/raw/image_urls.json --output-dir ../data/rocom/cleaned` 生成 469 个技能且无 warning；`python -m app.data_pipeline.rocom.importer --cleaned-dir ../data/rocom/cleaned` dry-run 后再 `--commit` 写入本地 DB；星陨技能操作 seed dry-run 后 commit，最终保留 10 个结构化星陨技能操作。
- 后端全量测试 `python -m pytest -q`：`60 passed`，仍有 FastAPI `on_event` deprecation warnings。
- 后端全量 Ruff `python -m ruff check app` 通过。
- BWIKI 2026-06-09 全量重爬与导入已验证：爬虫获取 469 条精灵、496 条技能图鉴记录；cleaned 输出 469 个精灵、496 个技能、22188 条精灵可学习技能、113 条属性克制规则。导入前 dry-run 摘要与正式 commit 摘要一致：新增 28 个精灵、更新 437 个精灵、跳过 4 个缺六维线上空页、创建 27 个技能、更新 469 个技能，并保留 199 条缺六维精灵旧 BWIKI 技能关系。此前旧候选存量数据已清空并 VACUUM，数据库从约 1.33GB 回收到约 6.1MB；本轮 0006 迁移负责删除旧表结构。
- 本轮数据管线重构和数据库刷新后，后端全量测试 `python -m pytest -q`：`108 passed`，仍有 FastAPI `on_event` deprecation warnings；后端 Ruff、前端 typecheck/build、相关中文文件 mojibake 扫描和 `git diff --check` 均通过。
- 2026-06-10 最终解耦清理后，后端全量测试 `python -m pytest -q`：`89 passed`，仍有 FastAPI `on_event` deprecation warnings；`python -m ruff check app`、前端 `npm.cmd run typecheck`、`npm.cmd run build`、本轮改动范围 mojibake 扫描和 `git diff --check` 均通过。旧候选模块名、旧观察字段和旧硬筛选字段扫描未发现后端/前端残留；当前工作库执行 Alembic 到 `0006_drop_legacy_candidate_tables` 后，`build_candidate` / `calculation_cache` 表不存在。
- 2026-06-10 继续完善 `EventReplayService` 后，`replay-from` 已可按非作废事件流重建最终状态实例，并为每个非作废事件重新生成事件后快照、回填 `BattleEvent.snapshot_id`，旧绑定快照会软删除以避免重复重放堆积；后端全量测试 `python -m pytest -q`：`89 passed`，仍有 FastAPI `on_event` deprecation warnings；`python -m ruff check app` 和前端 `npm.cmd run build` 均通过。
- 2026-06-10 完成实时估计解释与天气/状态 modifier 最小闭环后，estimate evidence 已返回 `explanation`，前端可展示公式输入缺项、快照状态数量、天气/状态未映射提示和 unknown factors；后端全量测试 `python -m pytest -q`：`90 passed`，仍有 FastAPI `on_event` deprecation warnings；`python -m ruff check app` 和前端 `npm.cmd run build` 均通过。
- 2026-06-10 补齐基础天气/状态规则后，`ModifierResolver` 已可从快照解析雨天水系 1.75 天气倍率、识别暴风雪无直接攻击增伤、解析力量增效物攻+100% 能力等级；rocom cleaner 已可把落雨、冬至、力量增效清洗为结构化 `effect_operations_json`，本地库已通过 dry-run 后 commit 相关 effect/skill operation 数据。聚焦测试 `python -m pytest app/tests/test_modifier_resolver.py app/tests/test_rocom_cleaner_defense_rules.py app/tests/test_estimate_service.py -q`：`23 passed`。
- 2026-06-11 完成阶段 F evidence 解释增强后，`EnemyPanelEstimateEvidence.explanation` 已包含来源事件、快照 ID、公式关键倍率、约束变化、未收窄原因和冲突摘要，前端实时估计面板已展示这些内容。聚焦验证：`python -m pytest app/tests/test_estimate_service.py -q`：`12 passed`；`python -m ruff check app/services/estimate_service.py app/tests/test_estimate_service.py` 通过；前端 `npm.cmd run typecheck` 通过。
- 2026-06-11 新增技能规则人工维护入口后，后端 `GET /skills/review` 可按审阅状态列出技能，`PUT /skills/{skill_id}/rules` 可保存明确结构化规则或仅标记模糊/待确认；前端规则库技能页已接入 JSON 编辑器。聚焦验证：`python -m pytest app/tests/test_skill_rules_api.py -q`：`3 passed`；`python -m ruff check app/api/v1/endpoints/skills.py app/schemas/static.py app/tests/test_skill_rules_api.py` 通过；前端 `npm.cmd run typecheck` 通过。
- 2026-06-11 完成技能逐条审阅第一批后，新增技能审阅批次导入器，默认 dry-run、显式 `--commit` 写库；本地库已 commit 6 条人工属性/速度状态定义和 40 条技能审阅结果。导入 dry-run 与 commit 摘要一致：状态定义新增 6 条；技能更新 40 条，状态分布为 20 structured、10 partial、9 needs_review、1 ambiguous。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py -q`：`23 passed`；`python -m ruff check app/data_pipeline/skill_rule_reviews/importer.py app/tests/test_skill_rule_review_importer.py` 通过；回读 `python -m app.data_pipeline.effects.importer --status --skip-init-db` 显示 active effect_definition 共 17 条。
- 2026-06-11 完成技能逐条审阅第二批后，导入器支持把 `future_hooks` 写入 `manual_review` 元信息，给体重公式、奉献、变形、复制等暂不实现机制保留接口但不进入执行链；本地库已 commit 6 条新属性/速度状态定义和第 41-90 条技能审阅结果。导入 dry-run 与 commit 摘要一致：状态定义新增 6 条；技能更新 50 条，状态分布为 18 structured、22 partial、10 needs_review。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py -q`：`23 passed`；`python -m ruff check app` 通过；后端全量测试最终 `python -m pytest -q`：`107 passed`，仍有 16 个 FastAPI `on_event` deprecation warnings。第一次全量测试曾出现一次同回合防御消费测试未通过，单测复跑和全量复跑均通过，暂按时间戳排序相关间歇风险记录。
- 2026-06-11 完成技能逐条审阅第三批后，本地库已 commit 6 条新属性/速度状态定义和第 91-190 条技能审阅结果。导入 dry-run 与 commit 摘要一致：状态定义新增 6 条；技能更新 100 条，状态分布为 40 structured、47 partial、13 needs_review。新增保留接口覆盖动态天气系别、按印记层数修正威力/费用、蓄力受击监听、携带技能组分支、生命比例交换、按增益极性驱散、减免转治疗等。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py -q`：`23 passed`；`python -m ruff check app` 通过；后端全量测试 `python -m pytest -q`：`107 passed`，仍有 16 个 FastAPI `on_event` deprecation warnings；本轮中文文件 mojibake 扫描通过。
- 2026-06-11 完成第一优先级机制补齐后，攻击技能 `response_rule` 可自动装载，技能槽运行时费用/威力覆盖接入，伤害事件 `condition_flags` 与同回合切换条件推断已同步到前后端。聚焦验证：`python -m pytest app/tests/test_rule_resolver.py app/tests/test_core_default_skill.py app/tests/test_damage_event_service_real_case.py -q`：`17 passed`；`python -m ruff check app/calculation/response_resolver.py app/calculation/rule_resolver.py app/services/battle_service.py app/services/damage_event_service.py app/schemas/event.py app/schemas/battle.py app/tests/test_rule_resolver.py app/tests/test_core_default_skill.py app/tests/test_damage_event_service_real_case.py` 通过；前端 `npm.cmd run typecheck` 和 `npm.cmd run build` 通过。
- 2026-06-11 完成工作台性格与理论伤害预览后，`/battles/{battle_id}/state` 已返回精灵当前性格、有效六维面板来源和技能 `damage_preview`；前端当前对位技能卡会展示对当前敌方的理论伤害/百分比，并可展开查看敌方场下全队。验证：`python -m pytest app/tests/test_core_default_skill.py -q`：`5 passed`；`python -m pytest -q`：`112 passed`，仍有 16 个 FastAPI `on_event` deprecation warnings；`python -m ruff check app` 通过；前端 `npm.cmd run typecheck` 和 `npm.cmd run build` 通过；本轮改动文件 mojibake 扫描和 `git diff --check` 通过。
- 2026-06-12 补齐敌方技能发现链路后，敌方 `skill_use` 和带 `skill_confirmed=true` 的伤害事件都会把新技能写入运行时技能槽；工作台敌方对位区域改为 4 个“未知”主槽 + 1 个额外技能输入，确认技能后显示该技能对我方的理论伤害。验证：`python -m pytest app/tests/test_core_default_skill.py -q`：`5 passed`；`python -m pytest -q`：`112 passed`，仍有 16 个 FastAPI `on_event` deprecation warnings；`python -m ruff check app` 通过；前端 `npm.cmd run build` 通过；本轮改动文件 mojibake 扫描和 `git diff --check` 通过。
- 2026-06-12 完成技能逐条审阅第四批后，本地库已 commit 6 条新属性修正状态定义和第 191-290 条技能审阅结果。导入 dry-run 与 commit 摘要一致：状态定义新增 6 条；技能更新 100 条，状态分布为 53 structured、33 partial、14 needs_review。新增保留接口覆盖吸血按伤害治疗、连击数修正、技能槽位置/交换、按生命/费用/力竭数量修正威力、换宠锁定、按极性/层数清除或转换状态、萌化/湿润等未确认状态。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py -q`：`23 passed`；`python -m ruff check app/data_pipeline/skill_rule_reviews/importer.py app/data_pipeline/effects/importer.py app/tests/test_skill_rule_review_importer.py` 通过；回读 `python -m app.data_pipeline.effects.importer --status --skip-init-db` 显示 active effect_definition 共 35 条。
- 2026-06-12 完成技能逐条审阅第五批和机制状态补齐后，本地库已 commit 机制/层数状态定义和第 291-390 条技能审阅结果。导入 dry-run 与 commit 摘要一致：状态定义累计 active 55 条；技能更新 100 条，状态分布为 48 structured、44 partial、8 needs_review。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py -q`：`29 passed`；`python -m ruff check app` 通过；本轮中文文件 mojibake 扫描和 `git diff --check` 通过。
- 2026-06-12 完成技能逐条审阅第六批后，本地库已 commit 第 391-490 条技能审阅结果。导入 dry-run 与 commit 摘要一致：技能更新 100 条，状态分布为 49 structured、36 partial、15 needs_review；未新增状态定义，active effect_definition 仍为 55 条。聚焦验证：`python -m pytest app/tests/test_skill_rule_review_importer.py app/tests/test_skill_rules_api.py app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py app/tests/test_core_default_skill.py -q`：`34 passed`；`python -m ruff check app` 通过；本轮改动文件 mojibake 扫描和 `git diff --check` 通过。
- 2026-06-12 完成技能逐条审阅收尾批后，本地库已 commit 第 491-496 条技能审阅结果。导入 dry-run 与 commit 摘要一致：技能更新 6 条，状态分布为 3 structured、2 partial、1 needs_review；全量 cleaned 技能 496 条累计状态为 231 structured、194 partial、70 needs_review、1 ambiguous。新增缺口主要是龙噬印记和蓄力/下次无需蓄力。
- 2026-06-12 阅读 `docs/03_系统设计/技能机制缺口回应.txt` 后，完成确认印记/萌化机制首批落地；对应状态定义和技能规则已整合进 `manual_skill_effect_definitions_all_20260612.json` / `manual_skill_rule_reviews_all_20260612.json`。后端新增按层数百分比技能修正、回合末/入场资源变化、龙噬印记 3 能耗技能触发双攻增益，落地萌化印记属性增益 +1 层、初始首发/返场迸发窗口与具体效果记录、蓄力第一次扣能和同技能释放、返场后端语义。仍保留迸发历史继承、蓄力受击/可用防御技能高级分支、风起先手自动判定、萌化面板回退、迅捷、传动、脱离/打断和特殊动态公式。

新环境仍需先安装依赖：

```bash
cd backend
python -m pip install -e ".[dev]"
python -m pytest -q
```

## 下一步建议

后端 MVP 的完整阶段路线见：

```text
docs/03_系统设计/后端MVP完成路线_v0.1.md
```

当前建议立即推进：

1. 完善前端伤害后/切换后反馈，展示自动结算了哪些状态、跳过了哪些状态、为什么跳过。
2. 继续推进阶段 G：逐条审阅已收尾，下一步回到高优先级结构缺口（萌化、减速/降灵/风起/龙噬印记、迅捷/先手、蓄力、迸发历史、传动/槽位）确认与落地。
3. 扩展实时面板估计反向推导：把当前普通攻击最小公式的 HP/双防/双攻低置信范围，继续扩展到应对、减伤、天气、状态上下文和速度先后手约束。
4. 继续推进前端实时估计面板：补充重放结果提示，以及更多复杂规则未命中原因展示。
5. 在 `EventReplayService` 当前闭环基础上，继续覆盖自动结算副作用重演。
6. 头像识别继续保持试验线：先补评估样本、误识别案例和人工确认闭环，稳定前不提交为正式能力。

## 当前推进路线记录

- 2026-12-22 续跑 NRC 赛季培养数据抓取：674 条详情页均已访问，提取到 746 个进化链分支记录；培养接口成功 141 条，失败 533 条（521 条 HTTP 429、12 条 HTTP 404）。遵守 60 秒冷却后抽测仍被 429 拦截。失败清单在 `data/rocom/raw/nrc_pet_usage_failed_20261222.json`，当前只可 dry-run，导入器会拒绝不完整批次的 `--commit`。
  该旧 NRC 培养接口失败记录仅作历史留档，当前赛季培养数据已切换到 Candymo PVP 接口，不再依赖这批不完整结果。

后续围绕“通过计算解释伤害，并用观测伤害倒推敌方配置”的核心目标推进：

1. 先修基础一致性：统一状态分类枚举和叠层规则取值，避免状态导入后行为不一致。
2. 设计状态定义数据源格式，提供 dry-run 导入 `effect_definition` 的能力。
3. 先补状态定义：灼烧、中毒、寄生、冻结、棘刺印记、中毒印记、星陨印记，以及必要天气。
4. 实现状态伤害计算：灼烧、中毒、寄生、冻结阈值、棘刺。
5. 实现星陨伤害计算：触发技能只负责判定和选择物攻/魔攻分支，实际伤害按幻系计算克制/抵抗。
6. 规则可审阅接口、状态实例挂载校验、最小结束回合接口和阶段 C 自动结算已落地。
7. 自动结算稳定后，`EffectOperationExecutor` 已完成阶段 D；`ModifierResolver` / `ResponseResolver` 已有阶段 E 最小闭环，后续补完整应对/防御独立结算层。
8. 计算稳定后继续收敛实时面板估计主流程：Observation 默认更新属性约束和估计 evidence，不再回到旧候选空间落库筛选。

- 2026-06-12 完成状态层数/吸血/锁定机制补齐后，新增手动指定消层、按极性驱散/翻倍、吸血向下取整、状态型技能威力/连击/能耗层数修正和换宠锁定冲突提示。验证：机制状态定义 seed dry-run 通过；`python -m pytest app/tests/test_effect_operation_executor.py app/tests/test_modifier_resolver.py app/tests/test_core_default_skill.py -q`：`29 passed`；后端全量 `python -m pytest -q`：`118 passed`，仍有 16 个 FastAPI `on_event` deprecation warnings；`python -m ruff check app`、前端 `npm.cmd run build`、本轮改动文件 mojibake 扫描和 `git diff --check` 均通过。
- 2026-06-12 完成技能逐条审阅第六批和收尾批后，全量 cleaned 技能 496 条审阅完成，历史分批结果已整合进正式总文件并从工作树移除。累计 `structured` 231 条、`partial` 194 条、`needs_review` 70 条、`ambiguous` 1 条；后续进入机制缺口统筹与逐类落地阶段。

- 2026-06-12 新增运行时有效形态/退化手动处理：前后端提供 `runtime-form` 调整入口，原始精灵身份保持不变，保留性格与六维培养并按所选有效形态种族值重算面板；伤害预览、本系与属性读取已改为使用有效形态。该操作不会触发普通切换、返场、入场结算或首回合机制。

- 2026-07-13 新增独立进化链静态表与 seed 导入：`elf_evolution_chain` / `elf_evolution_stage` 将每只精灵绑定到对应进化链，工作台运行时有效形态选择优先加载当前精灵可进化/退化的链内形态；切换时继续沿用既有 `runtime-form` 逻辑，保留性格与六维培养。

- 2026-07-14 设置页补充“单独录入精灵进化链规则”入口：已有精灵基础数据的旧库可先 dry-run，再将 `backend/app/seed/elf_evolution_chains.json` 写入 `elf_evolution_chain` / `elf_evolution_stage`，无需重新导入 BWIKI cleaned 数据。

- 2026-07-18 清理未接入的第三方识图资料，仅保留已经迁移为本项目自研头像识别链路的试验性代码/测试改造；头像识别效果尚未达到可用主线，相关工作区改动暂不提交。

- 2026-07-21 新增星陨伤害计算器首版：后端提供只读 `POST /api/v1/damage-calculator/starfall-combo`，复用本地技能、精灵面板、属性克制与现有伤害公式链，返回触发技能伤害、星陨印记伤害、总伤害、扣血比例、剩余 HP 与解释链；前端侧边栏新增“工具包”分组，将独立伤害计算器与星陨伤害计算器归类展示。该功能不迁移外部项目数据或 UI，不联网抓取 BWIKI，也不写入战斗事件/evidence。
