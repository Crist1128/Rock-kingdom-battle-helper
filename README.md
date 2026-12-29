# Rock PVP Helper · 洛克王国世界对战助手

把助手和游戏并排打开，手动记录对局。战斗工作台会根据双方配置和当前状态，比较速度、估算技能伤害，并提示哪些技能可能击倒对手。

[快速开始](#快速开始) · [下载公共数据包](https://github.com/Crist1128/Rock-kingdom-battle-helper/releases) · [项目进度](PROJECT_STATUS.md)

![战斗工作台实机截图，烈火战神对阵圣光迪莫，左右两侧分别显示队伍血量和敌方配置](docs/screenshots/workbench.png)

图中烈火战神的速度比圣光迪莫快 13 点。技能优先级相同时，预计我方先手。按右侧配置估算，**火云车**可造成 295 点伤害，超过敌方预计剩余的 272 点生命。

> 紫色技能卡是对手的热门攻击参考，录入实际行动后才会记为已知技能。敌方配置、部分技能机制和伤害公式仍有不确定性，斩杀提示仅供参考。

## 快速开始

准备 **Python 3.12+** 和 **Node.js**（推荐 22）。在 Windows 上，用 PowerShell 进入项目根目录，激活 Python 环境后执行以下命令。

```powershell
python -m pip install -e "./backend[dev]"
Set-Location frontend
npm.cmd ci --no-audit --no-fund
Set-Location ..
.\scripts\start_dev.cmd
```

启动脚本会打开[本地助手](http://127.0.0.1:5173)。连接期间显示等待动画，迁移时显示进度和已复制的数据量。页面会在数据库就绪后自动进入助手。后续在同一环境执行 `.\scripts\start_dev.cmd` 即可。需要分开启动或排查问题时，参阅[安装与启动指南](项目导入与启动.md)。

Windows 脚本先检查 Python、Node.js、npm、项目依赖和端口。单独运行 `.\scripts\start_dev.cmd --check` 可只做自检。首次迁移后，先核实配置和对局，再到「设置 → 数据存储 → 旧版数据清理」预览重复文件。确认后移入回收站。请保留当前用户库和迁移快照，勿直接删除整个 `data` 目录。

**Windows 数据位置**　默认保存在 `%LOCALAPPDATA%\RockPVPHelper`，可在「设置 → 数据存储」查看。旧版升级前请关闭旧程序，在原项目目录启动一次新版，程序会自动复制旧库、资源和备份，保留原文件。同一 Windows 账户下的默认安装共用这份数据。自定义路径及双库冲突请看[迁移说明](项目导入与启动.md#数据目录与旧版升级)。

1. **导入资料**　从 [GitHub Releases](https://github.com/Crist1128/Rock-kingdom-battle-helper/releases) 下载 `RockPVP_Public_*.zip`，跳过 `Source code`。打开「设置 → 离线数据包 → 导入数据」，拖入原始 ZIP，保留全部模块，核对预览后点击「导入所选数据」。无需解压或运行爬虫。
2. **建立队伍**　在「己方配置」选择精灵，血脉默认取本系，可在精灵头像旁改选。设置性格、资质和携带技能后保存配置。
3. **开始对战**　在「战斗」页创建战斗，录入双方阵容并确认首发。进入工作台后，调整敌方性格或资质即可查看伤害变化。

**更新资料**　先更新程序并重启，再按第 1 步导入新版公共包。确认后自动备份并覆盖同 ID 资料，保留个人配置、队伍和战斗记录。建议先打完当前对局，避免中途切换数据版本。

**从零开始**　仅在确实要删除全部配置、队伍和对局时，导入完整公共包并勾选[清空并重新开始](docs/02_系统设计/离线数据包.md#清空并重新开始)。系统会先创建并校验一份本地个人备份。

只想试算时，导入资料后直接打开「工具包」，无需创建战斗。伤害计算器能根据实战伤害反推攻防配置，星陨计算器会分别列出技能伤害和印记伤害。

## 更多实机截图

<details>
<summary>对手换宠后还能打多少伤害？</summary>

将鼠标移到技能卡的「场下伤害」，即可查看同一招对其余精灵的伤害和斩杀提示。

![火云车对五只场下精灵的理论伤害，武斗酷猫和雪影娃娃标有理论斩杀](docs/screenshots/bench-damage.png)

</details>

<details>
<summary>对战中发现我方性格或资质填错了？</summary>

点击我方血条下的性格与资质，按加成属性查找性格。「应用到本场」只影响当前对局，「应用到全局」还会同步到选定的己方配置。

![调整本局培养，按速度加成选择开朗性格并调整三项资质](docs/screenshots/training.png)

</details>

<details>
<summary>星陨印记能追加多少伤害？</summary>

在「工具包 → 星陨伤害计算器」选择双方精灵和触发技能。图中以满血圣光迪莫为目标，火云车造成 295 点伤害，三层星陨追加 48 点，合计 343 点。

![浅色模式下的星陨计算器，展示双方性格、资质、星陨层数和伤害明细](docs/screenshots/starfall.png)

</details>

## 资料管理与开发

- 工作台默认启用[5 组战斗规则（25 招）](docs/03_附件/S5第七阶段首批切换.md)。分组随程序提供，维护者可通过 `BATTLE_RULE_GROUPS` 单独回退。

- 分享资料请[导出公共包](docs/02_系统设计/离线数据包.md)。**个人备份未加密，含配队和战斗记录，请勿公开。**
- 维护者可在「设置 → 连接与管理 → 本机维护工具」调试[数据源](backend/app/data_pipeline/rocom/README.md)。日常使用无需配置爬虫密钥。
- [前端](frontend/README.md) · [后端](backend/README.md) · [接口文档](docs/02_系统设计/前后端接口文档.md) · [桌面捕获实验](tools/capture-agent/README.md)。识屏候选仍需人工确认。

## 数据来源与署名

图鉴、头像、技能及属性资料来自[洛克王国世界 BWIKI](https://wiki.biligame.com/nrc/精灵列表) 和[洛克王国 BWIKI](https://wiki.biligame.com/rocom/)。PVP 培养统计来自 [Candymo](https://app.candymo.com/pets/3004)，进化链结合两站资料整理。

本项目整理了精灵编号映射、热门攻击技能和战斗规则。引用或再分发时请保留原始来源、项目链接、版本及修改说明。BWIKI 相关内容遵循 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)（署名、非商业性使用、相同方式共享）。该协议仅指相关数据，代码与其他素材的许可请分别查阅对应的授权说明。
