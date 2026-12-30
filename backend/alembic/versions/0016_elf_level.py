"""为配置和本局精灵增加等级，既有记录保留原 60 级面板。"""

import sqlalchemy as sa

from alembic import op

revision = "0016_elf_level"
down_revision = "0015_player_build_bloodline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("player_elf_build", "battle_elf_state"):
        op.add_column(table, sa.Column("level", sa.Integer(), nullable=False, server_default="60"))


def downgrade() -> None:
    for table in ("battle_elf_state", "player_elf_build"):
        op.drop_column(table, "level")
