"""战斗状态查询的数据读取边界。"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.estimate import EnemyPanelEstimate


@dataclass(slots=True)
class BattleStateRows:
    """一次状态查询所需的批量数据库结果。"""

    elves: list[BattleElfState]
    effects: list[BattleEffectInstance]
    skill_slots: list[BattleSkillSlot]
    estimates: list[EnemyPanelEstimate]


class BattleStateQueryService:
    """集中读取战斗状态，避免业务服务同时承担查询组装细节。"""

    def __init__(self, db: Session) -> None:
        self.db = db

    def load(self, battle_id: str) -> BattleStateRows:
        """按固定批次读取状态数据，保持查询数量与队伍规模无关。"""
        elves = list(
            self.db.scalars(
                select(BattleElfState).where(BattleElfState.battle_id == battle_id)
            ).all()
        )
        effects = list(
            self.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == battle_id,
                    BattleEffectInstance.is_active.is_(True),
                )
            ).all()
        )
        skill_slots = list(
            self.db.scalars(
                select(BattleSkillSlot).where(BattleSkillSlot.battle_id == battle_id)
            ).all()
        )
        estimates = list(
            self.db.scalars(
                select(EnemyPanelEstimate).where(
                    EnemyPanelEstimate.battle_id == battle_id,
                    EnemyPanelEstimate.deleted_at.is_(None),
                )
            ).all()
        )
        return BattleStateRows(elves, effects, skill_slots, estimates)
