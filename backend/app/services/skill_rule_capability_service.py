"""技能规则能力审计服务。

本模块只汇总技能规则 JSON 中已经有执行链的能力、仍保留的 future hook、
以及暂未支持的结构化操作，避免 API 层和审阅写入逻辑承担审计细节。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.static import SkillDefinition
from app.schemas.static import SkillRuleCapabilityAuditOut, SkillRuleCapabilityItem
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.skill_rule_review_service import skill_review_out
from app.services.slot_order_service import is_lever
from app.utils.json import loads_json

MINIMAL_EXECUTABLE_HOOKS = {
    "charge_before_attack",
    "charge_turn_mechanic",
    "charge_then_apply_effects",
    "next_skill_charge_requirement_override",
}
EXECUTABLE_WHEN_MARKED_HOOKS = {
    "persistent_skill_cost_modifier",
    "persistent_skill_power_modifier",
    "persistent_skill_use_count_modifier",
    "skill_set_composition_power_modifier",
}


def effect_operations(skill: SkillDefinition) -> list[dict[str, Any]]:
    """读取技能结构化 effect operations。"""
    operations = loads_json(skill.effect_operations_json, [])
    if not isinstance(operations, list):
        return []
    return [item for item in operations if isinstance(item, dict)]


def operation_type(operation: dict[str, Any]) -> str | None:
    """读取兼容命名下的操作类型。"""
    raw = operation.get("operation") or operation.get("op_type") or operation.get("type")
    return str(raw) if raw else None


def future_hooks(skill: SkillDefinition) -> list[dict[str, Any]]:
    """读取技能保留/可执行 future hooks。"""
    rule = loads_json(skill.damage_rule_json, {})
    if not isinstance(rule, dict):
        return []
    review = rule.get("manual_review")
    hooks = review.get("future_hooks") if isinstance(review, dict) else None
    if not isinstance(hooks, list):
        hooks = rule.get("future_hooks")
    if not isinstance(hooks, list):
        return []
    return [item for item in hooks if isinstance(item, dict)]


def future_hook_has_execution_path(hook: dict[str, Any], skill: SkillDefinition) -> bool:
    """判断 future hook 是否已经有最小执行链。"""
    hook_type = str(hook.get("hook_type") or "")
    if hook_type == "swap_skill_slot_positions" and is_lever(skill.raw_description):
        return True
    if hook_type in MINIMAL_EXECUTABLE_HOOKS:
        return True
    return hook_type in EXECUTABLE_WHEN_MARKED_HOOKS and hook.get("status") == "executable"



def build_skill_rule_capability_audit(db: Session) -> SkillRuleCapabilityAuditOut:
    """审计当前技能规则 JSON 中哪些机制已有执行链，哪些仍只是接口。"""
    skills = list(
        db.scalars(
            select(SkillDefinition)
            .where(SkillDefinition.deleted_at.is_(None))
            .order_by(SkillDefinition.skill_name)
        ).all()
    )
    review_status_counts: dict[str, int] = {}
    executable_operation_counts: dict[str, int] = {}
    unsupported_operation_counts: dict[str, int] = {}
    future_hook_counts: dict[str, int] = {}
    supported_future_hook_counts: dict[str, int] = {}
    reserved_future_hook_counts: dict[str, int] = {}
    examples: dict[str, list[str]] = {}

    supported_operations = EffectOperationExecutor.SUPPORTED_OPERATIONS
    for skill in skills:
        review_out = skill_review_out(skill)
        _count(review_status_counts, review_out.review_status)

        for operation in effect_operations(skill):
            op_type = operation_type(operation)
            if op_type is None:
                continue
            _append_example(examples, f"operation:{op_type}", skill.skill_name)
            if op_type in supported_operations:
                _count(executable_operation_counts, op_type)
            else:
                _count(unsupported_operation_counts, op_type)

        for hook in future_hooks(skill):
            hook_type = str(hook.get("hook_type") or "unknown")
            _count(future_hook_counts, hook_type)
            _append_example(examples, f"hook:{hook_type}", skill.skill_name)
            if future_hook_has_execution_path(hook, skill):
                _count(supported_future_hook_counts, hook_type)
            else:
                _count(reserved_future_hook_counts, hook_type)

    return SkillRuleCapabilityAuditOut(
        total_skills=len(skills),
        review_status_counts=review_status_counts,
        executable_operation_counts=executable_operation_counts,
        unsupported_operation_counts=unsupported_operation_counts,
        future_hook_counts=future_hook_counts,
        supported_future_hook_counts=supported_future_hook_counts,
        reserved_future_hook_counts=reserved_future_hook_counts,
        implemented_capabilities=_implemented_capabilities(examples),
        pending_capabilities=_pending_capabilities(
            reserved_future_hook_counts,
            unsupported_operation_counts,
            examples,
        ),
        risk_notes=[
            "审计只说明代码是否有执行链；复杂伤害公式未验证前仍不能用于硬排除候选。",
            "需要条件旗标的机制不会自动假定成功，例如风起先手、应对成功、迸发窗口。",
            "历史解释必须以事件快照为准；当前状态只用于工作台即时预览。",
        ],
    )


def _count(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1


def _append_example(examples: dict[str, list[str]], key: str, value: str) -> None:
    values = examples.setdefault(key, [])
    if value not in values and len(values) < 5:
        values.append(value)


def _implemented_capabilities(examples: dict[str, list[str]]) -> list[SkillRuleCapabilityItem]:
    return [
        SkillRuleCapabilityItem(
            key="trait_skill_grants",
            label="特性追加巧变、动态选择、镜像增益与入场空槽复制预演",
            implemented=True,
            tested=True,
            examples=["魔术帽", "异类", "长久保存制法", "衡量", "翻垃圾桶", "灾厄"],
            notes=("使用原有巧变范围优先，随机身份局内确认，巧变使用后恢复。"
                   "动态费用与逐段吸血独立，偷能替代原聚能，镜像阻断复制递归。"
                   "空槽及敌方最近技能须真实事件确认，自伤需独立冻结自身防御。"
                   "新增为内部候选流程，完整正式事务与页面仍待接入。"),
        ),
        SkillRuleCapabilityItem(
            key="versioned_burst_inheritance",
            label="版本化共享迸发继承与威胁特性确认",
            implemented=True,
            tested=True,
            examples=["雷暴", "踏雷", "预警", "先知", "哨兵"],
            notes=("校验实际触发来源、队伍与规则摘要，重复迸发只计一类，"
                   "踏雷普通返场逐招确认，应对成功继承全部，与雷暴和直接触发去重。"
                   "威胁由玩家通过事件接口确认，"
                   "预警与先知跨回合按实际确认叠加，哨兵每次入场只加一次并在行动后提示离场。"
                   "属性状态、事件快照、重复确认、撤销与回放接入正式事务，工作台提供双方确认卡。"),
        ),
        SkillRuleCapabilityItem(
            key="random_attribute_confirmation",
            label="随机属性层数的人工确认预演",
            implemented=True,
            tested=True,
            examples=["做好事", "吃独食", "叠加态", "混合态"],
            notes=(
                "玩家确认原始攻防速层数分配，严格校验总数、目标、行动及重复接受。"
                "永久仍为普通增减益，未确认不重置选择次数，不复用明暗配对次数。"
                "分配不包含营养液泡追加层数，不猜测速度层的数值换算。"
                "本组为内部纯流程，尚未接正式状态事务和完整页面。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="entry_profile_preview",
            label="血脉、捕捉球与骰子选择表预演",
            implemented=True,
            tested=True,
            examples=["稀兽花宝", "契约的形状", "游戏的本质"],
            notes=(
                "选择表绑定展开来源摘要和当前入场事件。骰子及柔软球均由玩家确认。"
                "区分受保护的自身增益、对手普通减益、来源在场光环与统一异常层数。"
                "稀兽花宝已接入确定血脉的正式入场状态、资源和离场清理。"
                "契约和骰子仍只输出提案，局内结果录入及正式光环消费者待接入。"
                "未接消费的选择表会阻止候选费用和伤害按零加成计算。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="staged_effect_and_successor_preview",
            label="伤害前实际状态、应对变身与下一只入场收益预演",
            implemented=True,
            tested=True,
            examples=["超级糖果", "腾挪", "保卫", "好象坏象", "茶多酚", "吉利丁片", "美拉德反应"],
            notes=(
                "超级糖果先确认本次实际新增萌化，明确零层表示失败，未知时暂停候选伤害。"
                "只增加本次威力，不追加第二次萌化或写永久成长。"
                "三种应对变身整局计数跨切换保留，按自身成功出招类别计数，"
                "黑白棋目标按版本绑定，变身不合成入场。"
                "下一只入场收益使用来源独立凭据，普通属性可清除、偷取和传递，"
                "特性免疫不传递，两者均在接收者离场结束。"
                "当前为只读提案与纯确认记录，尚未接正式状态、资源、形态事务和完整页面。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="payment_and_manual_skill_preview",
            label="生命代付、随机技能与定点替换预演",
            implemented=True,
            tested=True,
            examples=["骗局", "彼岸之手", "借用", "取念", "复写", "透镜实验"],
            notes=(
                "生命代付每点分别取整，选择时须保留生命，释放时按当前能量和费用重算；"
                "不足时普通技能扣除已有能量并死亡。彼岸之手 revision 2 代付最多扣到 1 血仍释放，"
                "revision 3 记录低于 10% 且无额外加费时不扣血，恰好 10% 和加费边界待核。"
                "旧 revision 1、2 保留各自历史行为。"
                "随机技能仅接受玩家局内确认，替换不继承原技能强化。"
                "本组目前为纯流程，尚未接管正式资源、死亡、技能槽事务及完整页面。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="healing_weather_and_history_preview",
            label="治疗替换、天气系别与历史加层预演",
            implemented=True,
            tested=True,
            examples=["甜心续航", "月相", "伪造账单", "天光", "超新星馈赠"],
            notes=(
                "甜心续航按双方各自实际萌化结果治疗，月相按真实累计溢出量过门槛；"
                "伪造账单保留含溢出的原始治疗量，天光更换系别后要求重新冻结倍率。"
                "超新星馈赠读取原精灵原技能的行动前历史，未知不补零。"
                "本组新增候选尚未自动写入正式状态或全部治疗入口。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="lifecycle_and_adjacent_preview",
            label="生命周期与邻接被动预演",
            implemented=True,
            tested=True,
            examples=["过曝", "齿轮扭矩", "机械变式", "轴承支撑", "画龙点睛"],
            notes=(
                "冻结累计历史、每回合原技能一次、邻接被动成长与条件免蓄力仍为预演；"
                "永久成长归原精灵原技能，邻接首尾环绕，免蓄力仍正常付费。"
                "杠杆置换已接正式四槽环形换位及作废后重放，见相邻技能槽能力。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="starwatch_starfall_consumption",
            label="守望星的满层伤害与半层消费",
            implemented=True,
            tested=True,
            examples=["守望星"],
            notes=(
                "正式星陨结算在伤害前冻结触发者特性，伤害按原层数，消耗层数向下取整；"
                "5 层消耗 2 层保留 3 层，沿用统一状态变更事件和快照。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="slot_growth_and_morph_preview",
            label="技能槽联动、累计门槛与巧变预演",
            implemented=True,
            tested=True,
            examples=["联动装置", "离岸流", "同频", "飞箭"],
            notes=(
                "两侧永久强化归原精灵原技能，累计门槛整局首次达标只发放一次；"
                "巧变身份由玩家确认，使用变出技能后自动恢复，切换不恢复。"
                "本组尚未自动写入正式技能槽和成长记录。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="cute_power_growth",
            label="撒娇实际萌化后的永久威力",
            implemented=True,
            tested=True,
            examples=["撒娇"],
            notes=(
                "正式整招完成入口先新增萌化，成功后授予普通永久威力，三连击只发整招奖励；"
                "旧 on_skill_use 和 after_damage 操作均跳过，避免重复发放。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="lethal_trait_preview",
            label="化茧与不死鸟致命保护预演",
            implemented=True,
            tested=True,
            examples=["化茧", "不死鸟"],
            notes=(
                "只读候选按冻结的实际伤害、萌化结果及整局触发次数求值；"
                "新版血气优先，血气有效时不请求萌化、不消费次数、不附加灼烧；"
                "未知来源不触发不死鸟，无法新增萌化不触发化茧。"
                "正式工作台尚未接管这两项特性的保护、灼烧和次数写入。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="effect_operations_core",
            label="结构化状态/天气/资源/清除/叠层操作",
            implemented=True,
            tested=True,
            notes="由 EffectOperationExecutor 执行；不支持的 op_type 会跳过并回显原因。",
        ),
        SkillRuleCapabilityItem(
            key="damage_response_modifier",
            label="防御/应对减伤与条件旗标",
            implemented=True,
            tested=True,
            notes="支持 defense_skill_id、response_*_success 和 condition_flags。",
        ),
        SkillRuleCapabilityItem(
            key="skill_slot_runtime_modifier",
            label="技能槽运行时威力/费用修正",
            implemented=True,
            tested=True,
            notes="支持永久费用/威力修正、状态来源费用/威力/连击修正。",
        ),
        SkillRuleCapabilityItem(
            key="confirmed_marks",
            label="湿润/光合/攻击/降灵/蓄势/减速/龙噬等确认印记",
            implemented=True,
            tested=True,
            notes="光合/降灵资源结算、龙噬触发和条件技能修正已有聚焦测试。",
        ),
        SkillRuleCapabilityItem(
            key="cute_mark_listener",
            label="萌化印记对新获得属性增益 +1 层",
            implemented=True,
            tested=True,
            notes="仅正向 stat_modifier；不作用于印记、天气、技能槽增益。",
        ),
        SkillRuleCapabilityItem(
            key="burst_window_record",
            label="首发、换入、返场与连续负荷的迸发判定",
            implemented=True,
            tested=True,
            notes="按最近入场事件判断时限，仅将已确认技能的具体迸发效果写入队伍历史。",
        ),
        SkillRuleCapabilityItem(
            key="charge_minimal_state_machine",
            label="蓄力最小状态机",
            implemented=True,
            tested=True,
            notes=(
                "第一次选择扣能并等待；再次选择同技能释放；改用被允许的其他技能或切换时取消。"
                "释放回合按当前已确认减益重新计算条件威力。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="return_to_field_marker",
            label="返场后端语义",
            implemented=True,
            tested=True,
            notes=(
                "回合末逐次返场，支持过载回路、重启、踏雷、集中、强制重启及安可。"
                "踏雷普通效果逐招确认，应对防御后继承全部，保留手动返场。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="season_rule_preview_engine",
            label="版本化赛季规则包只读预演",
            implemented=True,
            tested=True,
            notes=(
                "规则包能力依赖、测试向量和冻结输入重放已接入；预演只产生提案，"
                "尚未替代正式战斗结算。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="dedication_preview_and_input",
            label="奉献五类层数录入与受影响技能预演",
            implemented=True,
            tested=True,
            notes=(
                "已确认队伍奉献接入工作台伤害、连击和能耗。随机结果须局内确认，"
                "整招成功后施毒，吸血按各段实际伤害合并比例并向下取整。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="transmission_round_start",
            label="传动回合开始重排与事件重放",
            implemented=True,
            tested=True,
            notes="四槽完整且技能身份已知时按主轴规则重排；缺少事实会跳过并解释。",
        ),
        SkillRuleCapabilityItem(
            key="adjacent_slot_swap_preview",
            label="杠杆置换正式四槽环形交换与事件重放",
            implemented=True,
            tested=True,
            notes=(
                "已确认完成的使用按出招技能槽两侧交换，1 号与 4 号首尾相邻。"
                "整招仅完成时执行，使用者存活且四槽完整才交换；额外使用逐次交换，"
                "连击和补录伤害不重复触发。原技能及强化随槽位移动。来源事件作废后按有效事件重放。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="interrupt_and_cooldown_preview",
            label="应对打断与被打断技能冷却预演",
            implemented=True,
            tested=True,
            notes=(
                "要求确认实际打断成功及运行时槽位，蓄力不可打断；目前只生成提案，"
                "不自动取消或改写正式战斗事件。"
            ),
        ),
    ]


def _pending_capabilities(
    reserved_hook_counts: dict[str, int],
    unsupported_operation_counts: dict[str, int],
    examples: dict[str, list[str]],
) -> list[SkillRuleCapabilityItem]:
    pending = [
        SkillRuleCapabilityItem(
            key="cute_regression_panel",
            label="萌化导致种族值/面板回退",
            implemented=False,
            tested=False,
            notes="萌化层数已按当前进化链限制，示弱和赤子之心仅在新增萌化时发放增益。面板回退仍需手动调整。",
        ),
        SkillRuleCapabilityItem(
            key="advanced_charge_branches",
            label="蓄力期间受击改威力及复杂蓄力分支",
            implemented=True,
            tested=True,
            count=reserved_hook_counts.get("charge_damage_taken_power_formula", 0)
            + reserved_hook_counts.get("usable_while_charging", 0),
            examples=(
                examples.get("hook:charge_damage_taken_power_formula", [])
                + examples.get("hook:usable_while_charging", [])
            )[:5],
            notes=(
                "怨力打击按已确认的一段最终威力乘三，画龙点睛累计本精灵进入蓄力次数。"
                "仅聚能、允许蓄力改选的技能或特性可取消原招改选。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="dynamic_power_formulas",
            label="体重/速度差/防御差/生命比例/能耗等动态威力公式",
            implemented=False,
            tested=False,
            notes="按用户要求体重等公式暂不实现；其它动态公式需逐条确认输入与取整。",
        ),
        SkillRuleCapabilityItem(
            key="slot_transmission_transform_copy",
            label="变形、复制与技能跨角色交换",
            implemented=False,
            tested=False,
            notes=(
                "传动自动重排与杠杆置换环形换位已正式写入槽位并接入重放；"
                "随机技能身份、变形、复制及跨角色交换仍需局内确认或另行实现。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="force_switch_interrupt",
            label="脱离强制换人与打断结果正式落库",
            implemented=False,
            tested=False,
            count=reserved_hook_counts.get("force_switch_out", 0)
            + reserved_hook_counts.get("interrupt_responded_skill", 0)
            + unsupported_operation_counts.get("force_switch_out", 0),
            examples=(
                examples.get("hook:force_switch_out", [])
                + examples.get("hook:interrupt_responded_skill", [])
                + examples.get("operation:force_switch_out", [])
            )[:5],
            notes=(
                "打断与冷却已有只读预演并单独列在已实现能力；"
                "尚未将其接入正式事件取消、冷却写入或自动换人流程。"
            ),
        ),
        SkillRuleCapabilityItem(
            key="dedication",
            label="奉献随机分配与条件分支",
            implemented=False,
            tested=False,
            count=reserved_hook_counts.get("dedication_gain", 0)
            + reserved_hook_counts.get("dedication_interaction", 0),
            examples=(
                examples.get("hook:dedication_gain", [])
                + examples.get("hook:dedication_interaction", [])
            )[:5],
            notes=(
                "固定奉献、整招中毒和逐段吸血已接入，"
                "随机分配需局内确认。"
            ),
        ),
    ]
    for op_type, count in sorted(unsupported_operation_counts.items()):
        pending.append(
            SkillRuleCapabilityItem(
                key=f"unsupported_operation:{op_type}",
                label=f"未支持结构化操作：{op_type}",
                implemented=False,
                tested=False,
                count=count,
                examples=examples.get(f"operation:{op_type}", []),
            )
        )
    return pending
