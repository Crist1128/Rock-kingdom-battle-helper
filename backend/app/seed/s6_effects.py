"""S6 旧公共包按需补齐状态，和静态数据导入使用同一份定义。"""

from pathlib import Path

from sqlalchemy.orm import Session

from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.static import EffectDefinition

S6_EFFECTS = Path(__file__).with_name("s6_effect_definitions.json")


def ensure_s6_effect(db: Session, key: str) -> None:
    """仅插入缺失定义，事务由调用方管理。"""
    if db.get(EffectDefinition, key) is not None:
        return
    rows = [row for row in read_effect_rows(S6_EFFECTS) if row["effect_id"] == key]
    if len(rows) != 1 or import_effect_definitions(db, rows)["effects_created"] != 1:
        raise ValueError(f"S6 状态定义缺失或无效 {key}")
