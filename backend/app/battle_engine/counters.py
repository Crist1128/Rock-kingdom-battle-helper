"""基于行动前观测的门槛条件。当前层数由状态快照提供，和累计量分开处理。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.schema import Frozen, Key, Use


class CountGate(Frozen):
    metric: Literal["applications", "layers_added", "largest_application", "energy_spent", "uses"]
    subject: Key | None = None
    scope: Literal["battle", "turn"]
    target: Literal["current_opponent", "opposing_side", "all"] = "all"
    minimum: int = Field(strict=True, ge=1)

    @property
    def kind(self) -> str:
        if self.metric == "uses":
            return "skill_used"
        if self.metric == "energy_spent":
            return "energy_spent"
        return "effect_added"

    @model_validator(mode="after")
    def check_subject(self) -> Self:
        if (self.kind == "energy_spent") != (self.subject is None):
            raise ValueError("仅能量统计不指定技能或状态 ID")
        if self.target != "all" and self.kind != "effect_added":
            raise ValueError("仅施加状态支持按对方过滤")
        return self

    def read(self, use: Use) -> int | None:
        history = use.history
        if history is None or self.kind not in history.complete:
            return None
        if self.kind == "effect_added" and self.subject in history.incomplete_subjects:
            return None
        if self.target == "current_opponent" and use.opponent_id is None:
            return None
        amounts = {}
        for f in history.facts:
            if f.kind != self.kind or f.actor_id != use.actor_id or f.subject != self.subject:
                continue
            if self.scope == "turn" and f.turn != history.turn:
                continue
            if self.target == "current_opponent" and f.target_id != use.opponent_id:
                continue
            if self.target == "opposing_side":
                if f.target_side is None:
                    return None
                if f.target_side == use.side:
                    continue
            amounts[f.event_id] = f.amount
        if self.metric in ("applications", "uses"):
            return len(amounts)
        if self.metric == "largest_application":
            return max(amounts.values(), default=0)
        return sum(amounts.values())
