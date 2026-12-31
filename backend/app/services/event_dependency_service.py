"""按显式来源追踪派生事件，统一作废与重放的有效性判断。"""

from collections import defaultdict, deque
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.event import BattleEvent
from app.utils.json import loads_json


class EventDependencies:
    """只读取本场显式关联，不凭技能同名、发生时间或修正关系推断依赖。"""

    def __init__(self, events: Iterable[BattleEvent]) -> None:
        self.events = {event.event_id: event for event in events}
        self.parents: dict[str, set[str]] = defaultdict(set)
        self.children: dict[str, set[str]] = defaultdict(set)
        for event in self.events.values():
            data = loads_json(event.payload_json, {})
            if not isinstance(data, dict):
                continue
            # action_event_id 包含人工关联的补录伤害，撤销原行动时也须撤销。
            if event.event_type in {"skill_use", "damage", "combo_damage"}:
                self._link(event.event_id, data.get("action_event_id"))
                runtime = data.get("skill_runtime")
                charge = runtime.get("charge") if isinstance(runtime, dict) else None
                if isinstance(charge, dict) and charge.get("phase") == "charge_released":
                    self._link(event.event_id, charge.get("preparation_event_id"))
            for key in ("induction_source", "photosynthesis_source", "trigger_battle_event_id"):
                self._link(event.event_id, data.get(key))
            if event.event_type == "effect_trigger" and data.get("trigger_type") in (
                "delayed_stun", "delayed_field",
            ):
                self._link(event.event_id, data.get("source_event_id"))
                self._link(event.event_id, data.get("turn_end_event_id"))
            if event.event_type == "effect_trigger" and data.get("effect_id") == "effect_freeze":
                self._link(event.event_id, data.get("freeze_source_event_id"))
            if event.event_type == "effect_trigger" and data.get("trigger_type") == "threat_watch":
                self._link(event.event_id, data.get("entry_source_event_id"))
            if event.event_type == "effect_trigger" and data.get("trigger_type") == "burst":
                self._link(event.event_id, data.get("source_event_id"))
            if event.event_type == "effect_trigger" and data.get("trigger_type") == "step_choice":
                self._link(event.event_id, data.get("entry_id"))
            if event.event_type == "switch_elf" and data.get("turn_end_event_id"):
                self._link(event.event_id, data["turn_end_event_id"])
                sources = data.get("return_sources")
                if isinstance(sources, list):
                    for source in sources:
                        self._link(event.event_id, source)
            # 旧自动结算未总在子事件上保存父 ID，可从父事件的执行摘要恢复。
            for key in ("settlement_events", "switch_in_settlement_events"):
                rows = data.get(key)
                if isinstance(rows, list):
                    for row in rows:
                        if isinstance(row, dict) and row.get("battle_event_id") in self.events:
                            self._link(row["battle_event_id"], event.event_id)

    @classmethod
    def load(cls, db: Session, battle_id: str) -> "EventDependencies":
        return cls(db.scalars(select(BattleEvent).where(BattleEvent.battle_id == battle_id)))

    def _link(self, child: str, parent: object) -> None:
        if isinstance(parent, str) and parent and child != parent:
            self.parents[child].add(parent)
            self.children[parent].add(child)

    def descendants(self, roots: Iterable[str]) -> set[str]:
        """队列遍历可处理多父依赖、历史循环和任意长链，避免递归深度限制。"""
        found = set(roots)
        queue = deque(found)
        while queue:
            for child in self.children.get(queue.popleft(), ()):
                if child not in found:
                    found.add(child)
                    queue.append(child)
        return found

    def invalid_ids(self) -> set[str]:
        """兼容旧库仅作废根事件的记录。缺失或跨对局来源也不能参与重放。"""
        roots = {
            key for key, event in self.events.items() if event.is_voided or event.deleted_at
        }
        roots.update(parent for values in self.parents.values() for parent in values
                     if parent not in self.events)
        return self.descendants(roots)

    def cascade_void(self, root: BattleEvent, reason: str | None) -> list[str]:
        """保留原始载荷、资源明细与快照，仅标记依赖事件失效以便审计。"""
        affected = []
        for key in sorted(self.descendants((root.event_id,)) - {root.event_id}):
            event = self.events[key]
            if event.is_voided or event.deleted_at:
                continue
            event.is_voided = True
            note = f"随来源事件 {root.event_id} 作废，原因为 {reason or '未填写'}"
            event.notes = f"{event.notes}；{note}" if event.notes else note
            affected.append(key)
        return affected
