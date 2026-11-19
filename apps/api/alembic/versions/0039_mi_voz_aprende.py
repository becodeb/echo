"""Mi voz aprende de las reuniones (services/voice_learning.py).

Revision ID: 0039
Revises: 0038
Create Date: 2026-11-19

- speakers.voice_print / voice_ms: la voz de una persona de la reunión que
  todavía no tiene nombre y puede ser alguien que grabó su voz. Se guarda a lo
  sumo unos días, por si alguien la nombra.
- voice_learnings: lo que el perfil de cada persona aprendió de cada reunión
  (un vector por reunión), para poder deshacerlo y no sumar dos veces.
"""
import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import UUID

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("speakers")}
    if "voice_print" not in columns:
        op.add_column("speakers", sa.Column("voice_print", Vector(256)))
    if "voice_ms" not in columns:
        op.add_column("speakers", sa.Column("voice_ms", sa.Integer()))
    if "voice_learnings" not in set(inspector.get_table_names()):
        op.create_table(
            "voice_learnings",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "sample_id", UUID(as_uuid=True),
                sa.ForeignKey("user_voice_samples.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column(
                "meeting_id", UUID(as_uuid=True), sa.ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("speaker_id", UUID(as_uuid=True), sa.ForeignKey("speakers.id", ondelete="SET NULL")),
            sa.Column("vector", Vector(256), nullable=False),
            sa.Column("source", sa.String(20), nullable=False),
            sa.Column("score", sa.Float()),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("sample_id", "meeting_id", name="uq_voice_learning_meeting"),
        )
        op.create_index("ix_voice_learnings_meeting_id", "voice_learnings", ["meeting_id"])


def downgrade() -> None:
    op.drop_table("voice_learnings")
    op.drop_column("speakers", "voice_ms")
    op.drop_column("speakers", "voice_print")
