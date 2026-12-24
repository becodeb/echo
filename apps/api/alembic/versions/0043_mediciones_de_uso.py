"""Mediciones de uso: la tabla, y el aviso a cada persona.

La página de privacidad promete avisar dentro de Echo antes de que se aplique
un cambio importante. Por eso va el aviso acá, y de cada persona no se guarda
nada hasta que lo cierra (routers/ui_usage.py). Quien se registre después no lo
recibe: acepta la página de privacidad nueva al crear la cuenta.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-24
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

KIND = "announcement:mediciones_de_uso"


def upgrade() -> None:
    # En una base nueva 0001 ya arma las tablas desde los modelos.
    if not sa.inspect(op.get_bind()).has_table("ui_events"):
        op.create_table(
            "ui_events",
            sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
            sa.Column("at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("person", sa.String(16), nullable=False),
            sa.Column(
                "organization_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            ),
            sa.Column("role", sa.String(20)),
            sa.Column("device", sa.String(10), nullable=False),
            sa.Column("installed", sa.Boolean(), nullable=False),
            sa.Column("session", sa.String(36), nullable=False),
            sa.Column("view", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("page", sa.String(80), nullable=False),
            sa.Column("target", sa.String(160)),
            sa.Column("from_page", sa.String(80)),
            sa.Column("via", sa.String(10)),
            sa.Column("ms", sa.Integer()),
            sa.Column("ok", sa.Boolean()),
            sa.Column("seen", postgresql.JSONB()),
        )
        op.create_index("ix_ui_events_at", "ui_events", ["at"])
    op.execute(
        f"""
        INSERT INTO notifications (id, user_id, organization_id, kind, title, body, link, created_at, updated_at)
        SELECT gen_random_uuid(), m.user_id, m.organization_id, '{KIND}',
               'Vamos a medir qué partes de Echo se usan',
               'Para mejorar Echo vamos a contar qué pantallas y botones se usan. No se guarda nada de lo que '
               'se dice o se escribe en Echo, ni tu nombre o tu email junto a esos datos. '
               'Está explicado en la página de privacidad.',
               '/legal/privacidad', now(), now()
        FROM organization_members m
        JOIN users u ON u.id = m.user_id AND u.deleted_at IS NULL
        JOIN organizations o ON o.id = m.organization_id AND o.deleted_at IS NULL
        WHERE NOT EXISTS (
            SELECT 1 FROM notifications n WHERE n.user_id = m.user_id AND n.kind = '{KIND}'
        )
        """
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM notifications WHERE kind = '{KIND}'")
    op.drop_table("ui_events")
