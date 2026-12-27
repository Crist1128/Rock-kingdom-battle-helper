"""保存阵容顺序供按顺序触发的自动换入规则使用。"""

import sqlalchemy as sa

from alembic import op

revision = "0014_lineup_order"
down_revision = "0013_resonance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "battle_elf_state",
        sa.Column("lineup_order", sa.Integer(), nullable=False, server_default="0"),
    )
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT state_id, battle_id, side FROM battle_elf_state "
        "ORDER BY battle_id, side, created_at, state_id"
    )).mappings()
    counters: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row["battle_id"], row["side"])
        order = counters.get(key, 0)
        bind.execute(
            sa.text(
                "UPDATE battle_elf_state SET lineup_order = :lineup_order "
                "WHERE state_id = :state_id"
            ),
            {"lineup_order": order, "state_id": row["state_id"]},
        )
        counters[key] = order + 1
def downgrade() -> None:
    op.drop_column("battle_elf_state", "lineup_order")
