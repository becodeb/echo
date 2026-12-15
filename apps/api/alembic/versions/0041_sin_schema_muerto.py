"""Fuera el schema que ningún código usa.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-15

- `speaker_profiles`: tabla preparada para perfiles de voz que nunca se
  implementó (los perfiles reales son `user_voice_samples` y
  `voice_learnings`). Nunca se escribió: está vacía.
- `organization_ai_settings.diarization_provider`: se guardaba y no lo leía
  nadie.
- `server_ai_settings.voice_agent_id/voice_agents/voice_agent_hash`: de
  "Hablar con Echo", que se sacó el 5/10/2026.

`voice_sessions` se queda a propósito: es el historial de consumo de "Hablar
con Echo" y se decidió conservarlo.

Con chequeos porque en una base nueva 0001 arma las tablas desde los modelos
(que ya no tienen nada de esto). El downgrade recrea todo vacío.
"""
import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

_DEAD_COLUMNS = (
    ("organization_ai_settings", "diarization_provider"),
    ("server_ai_settings", "voice_agent_id"),
    ("server_ai_settings", "voice_agents"),
    ("server_ai_settings", "voice_agent_hash"),
)


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("speaker_profiles"):
        op.drop_table("speaker_profiles")
    for table, column in _DEAD_COLUMNS:
        if column in _columns(table):
            op.drop_column(table, column)


def downgrade() -> None:
    if "diarization_provider" not in _columns("organization_ai_settings"):
        op.add_column("organization_ai_settings", sa.Column("diarization_provider", sa.String(40)))
    server = _columns("server_ai_settings")
    if "voice_agent_id" not in server:
        op.add_column("server_ai_settings", sa.Column("voice_agent_id", sa.String(80)))
    if "voice_agents" not in server:
        op.add_column("server_ai_settings", sa.Column("voice_agents", postgresql.JSONB()))
    if "voice_agent_hash" not in server:
        op.add_column("server_ai_settings", sa.Column("voice_agent_hash", sa.String(64)))
    if not sa.inspect(op.get_bind()).has_table("speaker_profiles"):
        op.create_table(
            "speaker_profiles",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "organization_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")),
            sa.Column("person_name", sa.String(200), nullable=False),
            sa.Column("embedding", Vector(256)),
            sa.Column("embedding_model", sa.String(80)),
            sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
        )
        op.create_index("ix_speaker_profiles_org", "speaker_profiles", ["organization_id"])
