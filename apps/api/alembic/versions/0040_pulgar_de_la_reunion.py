"""El pulgar de "¿Salió bien esta reunión?", para el medidor de calidad.

Revision ID: 0040
Revises: 0039
Create Date: 2026-11-19

Con chequeo porque en una base nueva 0001 ya arma las tablas desde los modelos.
Cuelga de 0039 ("Mi voz" aprende de las reuniones).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("meeting_ratings"):
        return
    op.create_table(
        "meeting_ratings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "meeting_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meetings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("reasons", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("meeting_id", "user_id", name="uq_meeting_rating_user"),
    )


def downgrade() -> None:
    op.drop_table("meeting_ratings")
