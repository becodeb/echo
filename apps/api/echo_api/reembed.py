"""Vuelve a calcular el índice de búsqueda con el modelo del servidor.

Se corre UNA vez después de desplegar la migración 0039 (que vació los
vectores viejos: eran de otro modelo y de otra dimensión) y de prender
LOCAL_EMBEDDINGS=true:

    python -m echo_api.reembed            # todo lo que no tiene vector
    python -m echo_api.reembed --contar   # solo dice cuánto falta, no toca nada
    python -m echo_api.reembed --max 2000 # como mucho esa cantidad (para ir de a poco)

Se puede cortar y volver a correr: solo calcula lo que falta, y guarda de a
tandas. No sale nada del servidor ni cuesta: es CPU (medido en 2 vCPU: unas 17
frases por segundo con un hilo, el valor de fábrica; las ~21.000 frases de
producción al 19/11/2026, unos veinte minutos; con EMBEDDINGS_THREADS=2, unas
28 por segundo). Mientras corre, la búsqueda por palabras sigue andando;
conviene correrlo sin reuniones en curso porque usa la CPU.
"""
import argparse
import asyncio
import time

from sqlalchemy import func, select

from .config import get_settings
from .db import SessionLocal
from .models import MemoryEntity, TranscriptSegment
from .services import embeddings
from .services.ai_settings import EmbeddingsConfig

BATCH = 64


async def _pending(db) -> tuple[int, int]:
    segments = await db.scalar(
        select(func.count()).select_from(TranscriptSegment).where(
            TranscriptSegment.is_final.is_(True), TranscriptSegment.embedding.is_(None)
        )
    )
    entities = await db.scalar(
        select(func.count()).select_from(MemoryEntity).where(MemoryEntity.embedding.is_(None))
    )
    return int(segments or 0), int(entities or 0)


async def _embed_pending(config: EmbeddingsConfig, model, text_of, where, limit: int | None, label: str) -> int:
    """De a tandas, lo que no tiene vector. Lo que falla se saltea y se avisa."""
    done = 0
    skipped: list = []
    started = time.monotonic()
    while limit is None or done < limit:
        async with SessionLocal() as db:
            size = BATCH if limit is None else min(BATCH, limit - done)
            query = select(model).where(model.embedding.is_(None), *where).order_by(model.id).limit(size)
            if skipped:
                query = query.where(model.id.notin_(skipped))
            rows = (await db.execute(query)).scalars().all()
            if not rows:
                break
            try:
                vectors = await embeddings.embed_texts(config, [text_of(row) for row in rows], org_id=None)
            except Exception as exc:  # noqa: BLE001 - una tanda mala no corta el resto
                print(f"  {label}: una tanda falló ({exc}); se saltea")
                skipped.extend(row.id for row in rows)
                continue
            for row, vector in zip(rows, vectors):
                row.embedding = vector
            await db.commit()
            done += len(rows)
        if done % (BATCH * 10) == 0:
            print(f"  {label}: {done} ({done / max(time.monotonic() - started, 0.1):.0f} por segundo)", flush=True)
    return done


async def main(count_only: bool, limit: int | None) -> None:
    async with SessionLocal() as db:
        segments, entities = await _pending(db)
    print(f"Sin vector: {segments} frases del transcript y {entities} entradas de la memoria.")
    if count_only:
        return
    if not get_settings().local_embeddings:
        print("LOCAL_EMBEDDINGS no está prendido: la búsqueda es por palabras y no hay nada que calcular.")
        return
    if not embeddings.local_available():
        print(f"No está el modelo ({embeddings.model_dir() / embeddings.MODEL_FILE}): nada que hacer.")
        return
    config = EmbeddingsConfig("local", embeddings.LOCAL_MODEL, "")
    started = time.monotonic()
    done = await _embed_pending(
        config, TranscriptSegment, lambda row: row.text, (TranscriptSegment.is_final.is_(True),), limit, "frases"
    )
    # Igual que al crearlas (services/memory_svc.py): "tipo: nombre".
    done += await _embed_pending(
        config, MemoryEntity, lambda row: f"{row.kind}: {row.name}", (), None if limit is None else max(limit - done, 0), "memoria"
    )
    print(f"Listo: {done} vectores en {time.monotonic() - started:.0f} s.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--contar", action="store_true", help="solo cuenta lo que falta")
    parser.add_argument("--max", type=int, default=None, help="como mucho esta cantidad")
    args = parser.parse_args()
    asyncio.run(main(args.contar, args.max))
