"""随机属性的人工确认纯流程。只保留原始层数，正式状态写入须统一事务。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Decision, plan
from app.battle_engine.rule_facts import metric_value
from app.battle_engine.schema import Frozen, Identifier, Use

StatName = Literal["physical_attack", "magic_attack", "physical_defense", "magic_defense", "speed"]


class StatLayers(Frozen):
    field: StatName = Field(description="玩家从局内确认的攻防速属性")
    layers: int = Field(strict=True, gt=0, description="该属性实际随机分配到的正整数层数")


class StatDistribution(Frozen):
    values: tuple[StatLayers, ...] = Field(description="随机基础分配，不含营养液泡额外获得的层")

    @model_validator(mode="after")
    def unique_fields(self) -> Self:
        if len({v.field for v in self.values}) != len(self.values):
            raise ValueError("同一属性请合并填写，不能重复")
        return self


class RandomStatRecord(Frozen):
    fingerprint: str = Field(description="确认时使用的规则版本内容摘要")
    battle_id: Identifier = Field(description="所属战斗")
    actor_id: Identifier = Field(description="原始出招精灵")
    action_id: Identifier = Field(description="实际技能使用事件")
    use_index: int = Field(strict=True, ge=1, description="额外技能使用的独立序号")
    skill_id: Identifier = Field(description="触发随机属性的原技能")
    source_slot: Identifier = Field(description="触发时技能槽")
    decision_key: Identifier = Field(description="统一事务接受及去重所用提案键")
    target_id: Identifier = Field(description="实际属性接收精灵")
    polarity: Literal["buff", "debuff"] = Field(description="普通增益或普通减益")
    permanent: bool = Field(strict=True, description="是否跨离场保留，均可被清除或传递")
    distribution: StatDistribution = Field(description="玩家确认的基础层数分配")
    choice_count_consumed: int | None = Field(
        description="同一原精灵原技能的选择使用计数，接受时清零，缺省表示不消费计数",
    )


def confirm_random_stats(
    program: Program, use: Use, decision: Decision, distribution: StatDistribution,
    *, applied: frozenset[str] = frozenset(),
) -> RandomStatRecord:
    """校验层数及当前提案，调用者须将记录、状态和计数重置原子接受。"""
    # 重新验证外来模型，避免 model_copy 或 model_construct 绕过严格输入校验。
    distribution = StatDistribution.model_validate(distribution.model_dump())
    current = plan(program, use, applied)
    if decision not in current.proposed:
        raise ValueError("需要当前行动尚未接受的随机属性提案")
    branch = next((b for b in program.branches if b.definition.id == decision.definition_id
                   and b.branch.key == decision.branch
                   and b.branch.operation == "random_stat_allocation"), None)
    if not branch or not decision.change or not decision.target or not decision.source_slot:
        raise ValueError("提案不是本次技能的随机属性请求")
    if sum(v.layers for v in distribution.values) != decision.change.value:
        raise ValueError("分配总层数必须等于随机属性请求，不含额外增益层数")
    count = (metric_value(use, "choice_uses_since_skill_use")
             if branch.mechanism.per_choice else None)
    return RandomStatRecord(
        fingerprint=program.fingerprint, battle_id=use.battle_id, actor_id=use.actor_id,
        action_id=use.action_id, use_index=use.use_index, skill_id=decision.definition_id,
        source_slot=decision.source_slot, decision_key=decision.key, target_id=decision.target,
        polarity=branch.mechanism.polarity, permanent=branch.mechanism.permanent,
        distribution=distribution, choice_count_consumed=count,
    )
