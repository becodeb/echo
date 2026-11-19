"""El índice de búsqueda pasa al modelo local: vectores de 384 dimensiones.

Revision ID: 0039
Revises: 0038
Create Date: 2026-11-19

Los vectores que había (1536 dimensiones, de un proveedor que Echo ya no usa)
no se pueden comparar con los nuevos (multilingual-e5-small, 384, calculados
en el servidor: services/embeddings.py), así que se vacían al cambiar el tipo
de la columna. Hasta volver a calcularlos queda la búsqueda por palabras, que
anda siempre (services/rag.py). Después de desplegar, una sola vez:

    python -m echo_api.reembed

Con chequeo porque en una base nueva 0001 ya arma las columnas desde los
modelos, con la dimensión de hoy.
"""
import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

DIM = 384
OLD_DIM = 1536
# (tabla, índice HNSW): los índices los crea 0001 por SQL crudo.
TABLES = (
    ("transcript_segments", "ix_segments_embedding"),
    ("memory_entities", "ix_memory_entities_embedding"),
)


def _resize(dim: int) -> None:
    bind = op.get_bind()
    for table, index in TABLES:
        current = bind.execute(
            sa.text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid = to_regclass(:table) AND attname = 'embedding' AND NOT attisdropped"
            ),
            {"table": table},
        ).scalar()
        if current is None or current == f"vector({dim})":
            continue
        op.execute(f"DROP INDEX IF EXISTS {index}")
        # Reescribe la tabla sin los vectores viejos (y devuelve el espacio).
        op.execute(f"ALTER TABLE {table} ALTER COLUMN embedding TYPE vector({dim}) USING NULL::vector({dim})")
        op.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table} USING hnsw (embedding vector_cosine_ops)")


def upgrade() -> None:
    _resize(DIM)


def downgrade() -> None:
    _resize(OLD_DIM)
