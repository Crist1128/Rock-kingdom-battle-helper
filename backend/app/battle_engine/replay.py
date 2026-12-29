"""将只读预演记录与规则版本绑定。预演记录不能当作正式侧写入成功的凭据。"""

from dataclasses import asdict
from pathlib import Path

from app.battle_engine.catalog import load_version
from app.battle_engine.compiler import Program
from app.battle_engine.planner import Plan, plan
from app.battle_engine.schema import Frozen, Key, Use
from app.services.data_packages.archive import digest, encode


class PreviewRecord(Frozen):
    """保留精确的输入和去重依据。重演不访问任何现时技能槽、状态或精灵。"""

    season: Key
    version: Key
    fingerprint: str
    before: Use
    applied: tuple[str, ...]
    decision_digest: str


def _summary(result: Plan) -> str:
    before = result.before.model_dump(mode="json")
    if not before["pre_damage_effects"]:
        del before["pre_damage_effects"]
    # 未记录条件快照的旧预演须沿用原摘要。
    if before["conditions"] is None:
        del before["conditions"]
    else:
        for field in ("entry", "attack_skill"):
            if before["conditions"][field] is None:
                del before["conditions"][field]
    if before["hit_index"] is None:
        del before["hit_index"]
        del before["hit_count"]
        # 逐段字段新增前的预演记录不含 hit_result，保持旧摘要可重放。
        del before["hit_result"]
    if before["skill_completion"] is None:
        # 整招完成事实新增前的预演记录不含 skill_completion。
        del before["skill_completion"]
    if before["target_poison_immunity"] is None:
        # 中毒免疫输入新增前的预演记录不含 target_poison_immunity。
        del before["target_poison_immunity"]
    if before["opponent_action"] is None:
        # 未支持反制目标前的预演记录没有 opponent_action。
        del before["opponent_action"]
    if before["choices"] is None:
        # 选择输入新增前的记录不带 choices。
        del before["choices"]
    if before.get("transmission") is None:
        # 传动快照新增前的预演记录不含 transmission。
        before.pop("transmission", None)
    for field in ("used_slot_position", "rule_facts", "reaction", "lethal_damage",
                  "trait_profile", "response_progress",
                  "burst_history", "step_inheritance", "threat_assessment", "grant_sources",
                  "buff_gain", "entry_skill_copy"):
        if before.get(field) is None:
            before.pop(field, None)
    if not before.get("morphed_slots"):
        before.pop("morphed_slots", None)
    if before.get("lethal_damage") and before["lethal_damage"]["blood_guard_active"] is None:
        before["lethal_damage"].pop("blood_guard_active")
    if before.get("reaction") and before["reaction"]["subject_id"] is None:
        before["reaction"].pop("subject_id")
    if before.get("reaction") and before["reaction"]["skill_id"] is None:
        before["reaction"].pop("skill_id")
    if before.get("reaction") and before["reaction"]["response_skill_id"] is None:
        before["reaction"].pop("response_skill_id")
    for field in ("overheal", "overheal_before", "maximum_hp"):
        if before.get("reaction") and before["reaction"][field] is None:
            before["reaction"].pop(field)
    return digest(
        encode(
            {
                "before": before,
                "decisions": [asdict(d) for d in result.decisions],
                "pending": result.pending,
            }
        )
    )


def record_preview(
    program: Program, use: Use, applied: frozenset[str] = frozenset()
) -> tuple[Plan, PreviewRecord]:
    result = plan(program, use, applied)
    return result, PreviewRecord(
        season=program.rules.season,
        version=program.rules.version,
        fingerprint=program.fingerprint,
        before=use,
        applied=tuple(sorted(applied)),
        decision_digest=_summary(result),
    )


def replay_preview(directory: Path, record: PreviewRecord) -> Plan:
    program = load_version(directory, record.season, record.version, record.fingerprint)
    result = plan(program, record.before, frozenset(record.applied))
    if _summary(result) != record.decision_digest:
        raise ValueError("预演与已保存的结果不一致，需核对输入和处理器版本")
    return result
