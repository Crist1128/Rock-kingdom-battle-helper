"""从本地静态数据库召回精灵、技能和性格候选。"""

from difflib import SequenceMatcher
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.static import ElfDefinition, NatureDefinition, SkillDefinition
from app.utils.json import loads_json
from app.voice.schemas import VoiceEntityMatch

ModelT = TypeVar("ModelT", ElfDefinition, SkillDefinition, NatureDefinition)


class VoiceEntityResolver:
    """本地实体解析器。名称和别名是事实来源，模糊匹配只用于候选召回。"""

    def __init__(self, db: Session) -> None:
        self.db = db

    def resolve(self, text: str, kind: str) -> list[VoiceEntityMatch]:
        if kind == "elf":
            rows = list(
                self.db.scalars(
                    select(ElfDefinition).where(ElfDefinition.deleted_at.is_(None))
                ).all()
            )
            return self._match(
                text,
                rows,
                lambda row: [row.elf_name],
                lambda row: row.elf_id,
                lambda row: row.elf_name,
            )
        if kind == "skill":
            rows = list(
                self.db.scalars(
                    select(SkillDefinition).where(SkillDefinition.deleted_at.is_(None))
                ).all()
            )
            return self._match(
                text,
                rows,
                lambda row: [row.skill_name, *self._json_aliases(row.alias_names_json)],
                lambda row: row.skill_id,
                lambda row: row.skill_name,
            )
        rows = list(
            self.db.scalars(
                select(NatureDefinition).where(NatureDefinition.deleted_at.is_(None))
            ).all()
        )
        return self._match(
            text,
            rows,
            lambda row: [row.nature_name],
            lambda row: row.nature_id,
            lambda row: row.nature_name,
        )

    @staticmethod
    def _json_aliases(raw: str | None) -> list[str]:
        value = loads_json(raw, [])
        return [str(item) for item in value] if isinstance(value, list) else []

    @staticmethod
    def _match(text: str, rows: list[ModelT], labels, get_id, get_name) -> list[VoiceEntityMatch]:
        scored: list[tuple[float, str, ModelT]] = []
        for row in rows:
            for label in labels(row):
                if not label:
                    continue
                if text == label:
                    score = 1.0
                    source = "exact"
                elif label in text or text in label:
                    score = 0.96
                    source = "alias"
                else:
                    score = SequenceMatcher(None, text, label).ratio()
                    source = "fuzzy"
                if score >= 0.55:
                    scored.append((score, source, row))
                    break
        scored.sort(key=lambda item: item[0], reverse=True)
        result: list[VoiceEntityMatch] = []
        seen: set[str] = set()
        for score, source, row in scored[:5]:
            entity_id = str(get_id(row))
            if entity_id in seen:
                continue
            seen.add(entity_id)
            result.append(
                VoiceEntityMatch(
                    kind="elf"
                    if isinstance(row, ElfDefinition)
                    else "skill"
                    if isinstance(row, SkillDefinition)
                    else "nature",
                    text=text,
                    entity_id=entity_id,
                    entity_name=str(get_name(row)),
                    confidence=round(score, 3),
                    source=source,
                )
            )
        return result
