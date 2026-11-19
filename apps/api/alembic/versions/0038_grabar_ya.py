"""Grabar ya: el botón rojo que graba con un toque, por persona.

Revision ID: 0038
Revises: 0037
Create Date: 2026-11-19

Lo pidió Vanina Gerstner (19/11): abrir Echo, tocar "Grabar" y que grabe, sin
armar la reunión antes. Por ahora se habilita a mano por persona.
"""
import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "quick_record" not in columns:
        op.add_column(
            "users",
            sa.Column("quick_record", sa.Boolean(), server_default=sa.false(), nullable=False),
        )


def downgrade() -> None:
    op.drop_column("users", "quick_record")
