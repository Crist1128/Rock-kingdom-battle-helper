"""一次性语音/文本指令到独立伤害计算器的编排服务。"""

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.calculation.levels import initial_level
from app.models.static import NatureDefinition
from app.schemas.damage_calculator import (
    DamageCalculatorCalculateInput,
    DamageCalculatorModifierInput,
    DamageCalculatorParticipantInput,
    DamageCalculatorTalentInput,
)
from app.services.estimate_service import EstimateService
from app.services.standalone_damage_service import StandaloneDamageService
from app.voice.deepseek_parser import DeepSeekParseError, DeepSeekParser
from app.voice.entity_resolver import VoiceEntityResolver
from app.voice.lexicon import STAT_ALIASES
from app.voice.schemas import VoiceDamageCommandInput, VoiceDamageCommandOut
from app.voice.transcript_normalizer import chinese_number, normalize_transcript


class DamageCommandService:
    """将完整指令解析为一份全量计算请求，不合并旧页面状态。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.resolver = VoiceEntityResolver(db)

    def process(self, payload: VoiceDamageCommandInput) -> VoiceDamageCommandOut:
        normalized = normalize_transcript(payload.transcript)
        warnings: list[str] = []
        matches: list[Any] = []
        attacker_match = self._entity_from_text(normalized, "attacker")
        defender_match = self._entity_from_text(normalized, "defender")
        skill_match = self._entity_from_text(normalized, "skill")
        if attacker_match:
            matches.append(attacker_match)
        if defender_match:
            matches.append(defender_match)
        if skill_match:
            matches.append(skill_match)

        parse_mode = "local"
        ds_candidates = {
            "attacker": [
                item.model_dump() for item in self.resolver.resolve(attacker_match.text, "elf")
            ]
            if attacker_match
            else [],
            "defender": [
                item.model_dump() for item in self.resolver.resolve(defender_match.text, "elf")
            ]
            if defender_match
            else [],
            "skill": [
                item.model_dump() for item in self.resolver.resolve(skill_match.text, "skill")
            ]
            if skill_match
            else [],
        }
        try:
            parsed = DeepSeekParser().parse(normalized, ds_candidates)
            if parsed:
                parse_mode = "deepseek"
                attacker_match = self._replace_from_ds(
                    parsed, "attacker_name", "elf", attacker_match
                )
                defender_match = self._replace_from_ds(
                    parsed, "defender_name", "elf", defender_match
                )
                skill_match = self._replace_from_ds(parsed, "skill_name", "skill", skill_match)
        except DeepSeekParseError as exc:
            warnings.append(str(exc))

        missing: list[str] = []
        if attacker_match is None:
            missing.append("攻击方精灵")
        if defender_match is None:
            missing.append("防御方精灵")
        if skill_match is None:
            missing.append("技能")
        if missing:
            return VoiceDamageCommandOut(
                transcript=payload.transcript,
                normalized_text=normalized,
                parse_mode=parse_mode,
                entity_matches=matches,
                warnings=warnings,
                missing_fields=missing,
            )

        attacker_stat, defender_stat = self._stats(normalized)
        power = self._number_after(normalized, "威力")
        layers = (
            self._number_after(normalized, "层")
            or self._number_before(normalized, "层")
            or self._number_after(normalized, "加持")
            or 0
        )
        attacker = self._participant(attacker_match.entity_id, attacker_stat, "攻击方", warnings)
        defender = self._participant(defender_match.entity_id, defender_stat, "防御方", warnings)
        modifiers = DamageCalculatorModifierInput(
            base_power_override=power,
            stat_stage_multiplier=(1 + layers * 0.1) if layers else None,
        )
        resolved = DamageCalculatorCalculateInput(
            attacker=attacker,
            defender=defender,
            skill_id=skill_match.entity_id,
            formula_type="attack",
            modifiers=modifiers,
        )
        defaults = ["未提及天气、减伤、连击时按独立计算器默认规则处理"]
        if power is None:
            defaults.append("未提及技能威力，使用数据库技能基础威力")
        if not layers:
            defaults.append("未提及能力层数，按 0 层处理")
        result = (
            StandaloneDamageService(self.db).calculate(resolved) if payload.auto_calculate else None
        )
        return VoiceDamageCommandOut(
            transcript=payload.transcript,
            normalized_text=normalized,
            parse_mode=parse_mode,
            resolved_form=resolved,
            entity_matches=matches,
            field_sources={
                "attacker": "语音/本地词典",
                "defender": "语音/本地词典",
                "skill": "语音/本地词典",
            },
            defaults_applied=defaults,
            warnings=warnings,
            calculation_result=result,
            metadata={"side_effect_policy": "read_only_no_battle_mutation"},
        )

    def _entity_from_text(self, text: str, role: str):
        if role == "skill":
            marker_text = text.split("用", 1)[1] if "用" in text else text
            marker_text = marker_text.split("打", 1)[0]
            candidates = self.resolver.resolve(marker_text, "skill")
            return candidates[0] if candidates and candidates[0].confidence >= 0.65 else None
        if role == "attacker":
            fragment = text.split("用", 1)[0]
        else:
            fragment = text.split("打", 1)[1] if "打" in text else text
        candidates = self.resolver.resolve(fragment, "elf")
        return candidates[0] if candidates and candidates[0].confidence >= 0.65 else None

    def _replace_from_ds(self, parsed: dict[str, Any], field: str, kind: str, current):
        value = parsed.get(field)
        if not isinstance(value, str) or not value:
            return current
        candidates = self.resolver.resolve(value, kind)
        return candidates[0] if candidates and candidates[0].confidence >= 0.65 else current

    @staticmethod
    def _stats(text: str) -> tuple[str | None, str | None]:
        attacker_text = text.split("用", 1)[0]
        defender_text = text.split("打", 1)[1] if "打" in text else ""

        def first_stat(fragment: str) -> str | None:
            found = [
                (fragment.find(alias), stat)
                for alias, stat in STAT_ALIASES.items()
                if alias in fragment
            ]
            return min(found, key=lambda item: item[0])[1] if found else None

        attacker = first_stat(attacker_text)
        defender = first_stat(defender_text)
        return attacker, defender

    @staticmethod
    def _number_after(text: str, marker: str) -> int | None:
        match = re.search(rf"{re.escape(marker)}([零一二两三四五六七八九十百\d]+)", text)
        return chinese_number(match.group(1)) if match else None

    @staticmethod
    def _number_before(text: str, marker: str) -> int | None:
        match = re.search(rf"([零一二两三四五六七八九十百\d]+){re.escape(marker)}", text)
        return chinese_number(match.group(1)) if match else None

    def _participant(self, elf_id: str, positive_stat: str | None, role: str, warnings: list[str]):
        config = EstimateService(self.db)._build_auto_default_config(elf_id)
        talents = DamageCalculatorTalentInput()
        nature_id = None
        if config:
            nature_id = config[0].get("nature_id")
            talents = DamageCalculatorTalentInput(**config[0]["individual_talent_distribution"])
        if positive_stat:
            nature = self.db.scalars(
                select(NatureDefinition).where(
                    NatureDefinition.positive_stat == positive_stat,
                    NatureDefinition.deleted_at.is_(None),
                )
            ).first()
            if nature:
                nature_id = nature.nature_id
            else:
                warnings.append(f"未找到{role}的{positive_stat}正面性格，使用默认性格")
        if not nature_id:
            fallback = self.db.scalars(
                select(NatureDefinition).where(NatureDefinition.deleted_at.is_(None))
            ).first()
            if fallback is not None:
                nature_id = fallback.nature_id
                warnings.append(f"{role}性格未能确定，已使用数据库首个可用性格作为默认值")
            else:
                warnings.append(f"{role}性格未能确定")
        elf = EstimateService(self.db)._require_elf(elf_id)
        return DamageCalculatorParticipantInput(
            level=initial_level(elf.ability),
            elf_id=elf_id,
            nature_id=nature_id,
            individual_talent_distribution=talents,
        )
