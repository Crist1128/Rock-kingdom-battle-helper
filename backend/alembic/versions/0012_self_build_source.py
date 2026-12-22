"""保留开局使用的己方配置编号，旧对局不猜测关联。"""

from alembic import op

revision = "0012_self_build_source"
down_revision = "0011_package_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite 支持直接追加默认 NULL 的引用列，避免重建含有战斗记录的表。
    op.execute(
        "ALTER TABLE battle_elf_state ADD COLUMN source_build_id VARCHAR "
        "REFERENCES player_elf_build(build_id)"
    )


def downgrade() -> None:
    op.drop_column("battle_elf_state", "source_build_id")
