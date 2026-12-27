"""镜像增益的纯确认记录，实际写入仍走统一状态与 EffectChangeEvent。"""

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import BuffGain, Frozen, Identifier, Use


class MirroredBuff(Frozen):
    battle_id: Identifier
    actor_id: Identifier
    key: Identifier
    source: BuffGain
    ordinary: bool = True
    mirrored: bool = True


def confirm_mirror(program: Program, use: Use, decision: Decision) -> MirroredBuff:
    """保留实际新增量和剩余期限，供普通增益入口清除、偷取、传递及营养液泡处理。"""
    if (decision not in plan(program, use).proposed or not decision.change
            or decision.change.unit != "requested_mirror_layers" or not use.buff_gain):
        raise ValueError("需要本次敌方实际新增普通增益的有效镜像提案")
    return MirroredBuff(battle_id=use.battle_id, actor_id=use.actor_id,
                        key=decision.key, source=use.buff_gain)
