"""Qué secciones del menú ve cada organización (colegio | empresa | ambas).

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-15

Todas arrancan en "ambas": nadie deja de ver lo que veía hasta que un admin
lo cambie en Ajustes → Organización.
"""
import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("organizations")}
    if "menu_mode" not in columns:
        op.add_column(
            "organizations",
            sa.Column("menu_mode", sa.String(20), server_default="ambas", nullable=False),
        )


def downgrade() -> None:
    op.drop_column("organizations", "menu_mode")
