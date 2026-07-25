"""Add source identity fields to elf definition.

Revision ID: 0010_elf_source_identity
Revises: 0009_elf_evolution_chains
Create Date: 2026-07-25
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0010_elf_source_identity"
down_revision: str | None = "0009_elf_evolution_chains"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add nullable source identity columns without changing existing elf_id references."""
    op.add_column("elf_definition", sa.Column("source_pet_id", sa.Integer(), nullable=True))
    op.add_column("elf_definition", sa.Column("source_name", sa.String(), nullable=True))
    op.add_column("elf_definition", sa.Column("source_form_name", sa.String(), nullable=True))
    op.add_column("elf_definition", sa.Column("source_page_key", sa.String(), nullable=True))
    op.add_column("elf_definition", sa.Column("source_identity_key", sa.String(), nullable=True))
    op.create_index(
        op.f("ix_elf_definition_source_pet_id"),
        "elf_definition",
        ["source_pet_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_elf_definition_source_identity_key"),
        "elf_definition",
        ["source_identity_key"],
        unique=False,
    )


def downgrade() -> None:
    """Remove source identity columns."""
    op.drop_index(op.f("ix_elf_definition_source_identity_key"), table_name="elf_definition")
    op.drop_index(op.f("ix_elf_definition_source_pet_id"), table_name="elf_definition")
    op.drop_column("elf_definition", "source_identity_key")
    op.drop_column("elf_definition", "source_page_key")
    op.drop_column("elf_definition", "source_form_name")
    op.drop_column("elf_definition", "source_name")
    op.drop_column("elf_definition", "source_pet_id")
