"""Add the chosen bloodline to each player elf build."""

import json

import sqlalchemy as sa

from alembic import op

revision = "0015_player_build_bloodline"
down_revision = "0014_lineup_order"
branch_labels = None
depends_on = None


_BLOODLINES = {
    "normal": "普通", "fire": "火", "water": "水", "grass": "草",
    "ice": "冰", "electric": "电", "poison": "毒", "wing": "翼",
    "earth": "地", "bug": "虫", "dragon": "龙", "ghost": "幽灵",
    "fighting": "武", "mechanical": "机械", "dark": "恶", "cute": "萌",
    "illusion": "幻", "light": "光",
}
_ALIASES = {name: key for key, name in _BLOODLINES.items()}
_ALIASES.update({
    "土": "earth", "石": "earth", "幽": "ghost", "恶魔": "dark", "暗": "dark",
})


def _default_bloodline(raw: str | None) -> str:
    try:
        elements = json.loads(raw or "[]")
    except (TypeError, ValueError):
        elements = []
    if isinstance(elements, list):
        for value in elements:
            item = str(value).strip().removesuffix("系").lower()
            canonical = _ALIASES.get(item, item)
            if canonical in _BLOODLINES:
                return _BLOODLINES[canonical]
    return "普通"


def upgrade() -> None:
    op.add_column("player_elf_build", sa.Column("bloodline", sa.String(), nullable=True))
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT player_elf_build.build_id, elf_definition.element_types_json "
        "FROM player_elf_build JOIN elf_definition "
        "ON elf_definition.elf_id = player_elf_build.elf_id"
    )).mappings()
    for row in rows:
        bind.execute(
            sa.text("UPDATE player_elf_build SET bloodline=:bloodline WHERE build_id=:build_id"),
            {
                "build_id": row["build_id"],
                "bloodline": _default_bloodline(row["element_types_json"]),
            },
        )


def downgrade() -> None:
    op.drop_column("player_elf_build", "bloodline")
