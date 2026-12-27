"""共鸣选择、实际血脉与首领特性的战斗快照，旧记录保留未知。"""

import sqlalchemy as sa
from alembic import op

revision = "0013_resonance"
down_revision = "0012_self_build_source"
branch_labels = None
depends_on = None

COLUMNS = {
    "battle": ("self_resonance", "enemy_resonance"),
    "battle_elf_state": ("bloodline", "leader_form_id"),
    "team_preset": ("resonance",),
    "team_preset_slot": ("bloodline",),
}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns:
            op.add_column(table, sa.Column(column, sa.String(), nullable=True))


def downgrade() -> None:
    for table, columns in reversed(COLUMNS.items()):
        for column in reversed(columns):
            op.drop_column(table, column)
