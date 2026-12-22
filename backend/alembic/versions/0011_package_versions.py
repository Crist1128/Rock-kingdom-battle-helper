"""按模块记录最近一次确认安装的公共数据版本。"""

import sqlalchemy as sa

from alembic import op

revision = "0011_package_versions"
down_revision = "0010_elf_source_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "package_module_version",
        sa.Column("module", sa.String(), primary_key=True),
        *[
            sa.Column(key, sa.String(), nullable=False)
            for key in (
                "package_id",
                "package_version",
                "season_id",
                "created_at",
                "installed_at",
                "strategy",
            )
        ],
    )


def downgrade() -> None:
    op.drop_table("package_module_version")
