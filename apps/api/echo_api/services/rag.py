"""RAG: embeddings del transcript + retrieval semántico con pgvector."""
import asyncio
import logging
import re
import uuid

from sqlalchemy import select, text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..models import Meeting, Speaker, TranscriptSegment
from .ai_settings import EmbeddingsConfig
from .embeddings import embed_texts

log = logging.getLogger("echo.rag")

EMBED_BATCH = 64
EMBED_PARALLEL = 4
# los segmentos cortos se agrupan en chunks de ~600 chars para mejor recall
CHUNK_TARGET_CHARS = 600


async def embed_meeting_segments(meeting_id: uuid.UUID, config: EmbeddingsConfig) -> int:
    """Genera embeddings para los segmentos finales sin embedding."""
    async with SessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(TranscriptSegment)
                    .where(
                        TranscriptSegment.meeting_id == meeting_id,
                        TranscriptSegment.is_final.is_(True),
                        TranscriptSegment.embedding.is_(None),
                    )
                    .order_by(TranscriptSegment.seq)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return 0
        # Los lotes a la vez (de a EMBED_PARALLEL): uno detrás de otro eran ~2 s
        # por lote, y en una reunión de 45 minutos (15 lotes) el índice era lo
        # último en terminar, medio minuto después del acta.
        batches = [rows[start : start + EMBED_BATCH] for start in range(0, len(rows), EMBED_BATCH)]
        gate = asyncio.Semaphore(EMBED_PARALLEL)

        async def embed(batch: list[TranscriptSegment]) -> list[list[float]]:
            async with gate:
                return await embed_texts(
                    config,
                    [segment.text for segment in batch],
                    org_id=batch[0].organization_id,
                    meeting_id=meeting_id,
                )

        results = await asyncio.gather(*(embed(batch) for batch in batches), return_exceptions=True)
        total = 0
        failure: BaseException | None = None
        for batch, vectors in zip(batches, results, strict=True):
            if isinstance(vectors, BaseException):
                failure = failure or vectors
                continue
            for segment, vector in zip(batch, vectors):
                segment.embedding = vector
            total += len(batch)
        # Lo que salió queda guardado aunque algún lote haya fallado (como antes).
        await db.commit()
        if failure is not None:
            raise failure
        await _record_embeddings(db, meeting_id, config, sum(len(segment.text) for segment in rows))
        return total


async def _record_embeddings(db, meeting_id: uuid.UUID, config: EmbeddingsConfig, characters: int) -> None:
    """Anota el consumo del índice (panel de consumo). Los tokens se estiman
    (~4 caracteres por token): la API no los devuelve por tramo."""
    from .plans import embedding_cost, record_usage

    tokens = max(1, characters // 4)
    cost = embedding_cost(config.model, tokens)
    try:
        meeting = await db.get(Meeting, meeting_id)
        await record_usage(
            db, kind="embeddings", provider=config.provider, model=config.model, unit="tokens",
            quantity=tokens, cost_usd=cost or 0.0,
            organization_id=meeting.organization_id if meeting else None,
            user_id=meeting.created_by if meeting else None, meeting_id=meeting_id,
            meta={"estimated": True, **({} if cost is not None else {"price_unknown": True})},
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - anotar el consumo nunca corta el índice
        log.warning("no se pudo anotar el consumo de embeddings de %s: %s", meeting_id, exc)


def _scope_filters(
    filters: str, params: dict, meeting_id: uuid.UUID | None, visible_ids: list[uuid.UUID] | None
) -> str:
    """Filtros comunes: una reunión puntual, las visibles para quien busca, sin borradas.

    visible_ids None = ve todas (admin); lista vacía = no ve ninguna.
    """
    filters += " AND s.meeting_id IN (SELECT m.id FROM meetings m WHERE m.deleted_at IS NULL)"
    if meeting_id:
        filters += " AND s.meeting_id = :meeting_id"
        params["meeting_id"] = str(meeting_id)
    if visible_ids is not None:
        filters += " AND s.meeting_id = ANY(CAST(:visible_ids AS uuid[]))"
        params["visible_ids"] = [str(value) for value in visible_ids]
    return filters


async def semantic_search_segments(
    db: AsyncSession,
    org_id: uuid.UUID,
    query_vector: list[float],
    limit: int = 12,
    meeting_id: uuid.UUID | None = None,
    visible_ids: list[uuid.UUID] | None = None,
) -> list[dict]:
    """Búsqueda por similitud coseno, SIEMPRE aislada por organización."""
    vector_literal = "[" + ",".join(f"{value:.6f}" for value in query_vector) + "]"
    params: dict = {"org_id": str(org_id), "limit": limit}
    filters = _scope_filters(
        "s.organization_id = :org_id AND s.embedding IS NOT NULL", params, meeting_id, visible_ids
    )
    query = sql_text(
        f"""
        SELECT s.id, s.meeting_id, s.seq, s.start_ms, s.end_ms, s.text, s.speaker_id,
               1 - (s.embedding <=> '{vector_literal}'::vector) AS similarity
        FROM transcript_segments s
        WHERE {filters}
        ORDER BY s.embedding <=> '{vector_literal}'::vector
        LIMIT :limit
        """
    )
    rows = (await db.execute(query, params)).all()
    if not rows:
        return []

    speaker_ids = {row.speaker_id for row in rows if row.speaker_id}
    speakers = {}
    if speaker_ids:
        for speaker in (
            (await db.execute(select(Speaker).where(Speaker.id.in_(speaker_ids)))).scalars().all()
        ):
            speakers[speaker.id] = speaker.display_name or speaker.label

    meeting_ids = {row.meeting_id for row in rows}
    meetings = {}
    for meeting in (
        (await db.execute(select(Meeting).where(Meeting.id.in_(meeting_ids)))).scalars().all()
    ):
        meetings[meeting.id] = meeting

    results = []
    for row in rows:
        meeting = meetings.get(row.meeting_id)
        results.append(
            {
                "segment_id": str(row.id),
                "meeting_id": str(row.meeting_id),
                "meeting_title": meeting.title if meeting else "",
                "meeting_date": meeting.started_at.isoformat() if meeting and meeting.started_at else None,
                "seq": row.seq,
                "start_ms": row.start_ms,
                "end_ms": row.end_ms,
                "speaker": speakers.get(row.speaker_id),
                "text": row.text,
                "similarity": float(row.similarity),
            }
        )
    return results


_TSQUERY_SPLIT = re.compile(r"[^0-9a-záéíóúüñ]+", re.IGNORECASE)


def build_or_tsquery(question: str) -> str:
    """Arma un tsquery con OR entre los términos de la pregunta.

    plainto_tsquery une TODOS los lexemas con AND, así que una pregunta en
    lenguaje natural ("¿qué se dijo sobre el presupuesto?") exige un segmento
    que contenga "dijo" Y "presupuesto" juntos y no devuelve nada. Con OR el
    ranking (ts_rank) decide la relevancia en vez de exigir coincidencia total.

    Las stopwords las descarta el diccionario 'spanish' de Postgres.
    """
    tokens = [token for token in _TSQUERY_SPLIT.split(question.lower()) if len(token) > 1]
    return " | ".join(tokens)


async def keyword_search_segments(
    db: AsyncSession,
    org_id: uuid.UUID,
    query: str,
    limit: int = 12,
    meeting_id: uuid.UUID | None = None,
    visible_ids: list[uuid.UUID] | None = None,
) -> list[dict]:
    """Full-text search (fallback sin embeddings y complemento del semántico)."""
    tsquery = build_or_tsquery(query)
    if not tsquery:
        return []
    params: dict = {"org_id": str(org_id), "q": tsquery, "limit": limit}
    filters = _scope_filters(
        "s.organization_id = :org_id AND s.tsv @@ to_tsquery('spanish', :q)", params, meeting_id, visible_ids
    )
    sql = sql_text(
        f"""
        SELECT s.id, s.meeting_id, s.seq, s.start_ms, s.end_ms, s.text, s.speaker_id,
               ts_rank(s.tsv, to_tsquery('spanish', :q)) AS rank
        FROM transcript_segments s
        WHERE {filters}
        ORDER BY rank DESC
        LIMIT :limit
        """
    )
    rows = (await db.execute(sql, params)).all()
    meeting_ids = {row.meeting_id for row in rows}
    meetings = {
        meeting.id: meeting
        for meeting in (
            (await db.execute(select(Meeting).where(Meeting.id.in_(meeting_ids)))).scalars().all()
        )
    }
    return [
        {
            "segment_id": str(row.id),
            "meeting_id": str(row.meeting_id),
            "meeting_title": meetings[row.meeting_id].title if row.meeting_id in meetings else "",
            "meeting_date": meetings[row.meeting_id].started_at.isoformat()
            if row.meeting_id in meetings and meetings[row.meeting_id].started_at
            else None,
            "seq": row.seq,
            "start_ms": row.start_ms,
            "end_ms": row.end_ms,
            "speaker": None,
            "text": row.text,
            "similarity": float(row.rank),
        }
        for row in rows
    ]


async def retrieve_context(
    db: AsyncSession,
    org_id: uuid.UUID,
    question: str,
    embeddings_config: EmbeddingsConfig | None,
    meeting_id: uuid.UUID | None = None,
    limit: int = 12,
    visible_ids: list[uuid.UUID] | None = None,
) -> list[dict]:
    """Retrieval híbrido: semántico si hay embeddings, keyword siempre.

    Sin meeting_id busca en toda la sede: quien llama pasa visible_ids
    (services/access.visible_meeting_id_list) para no devolver transcript de
    reuniones que esa persona no puede ver.
    """
    results: list[dict] = []
    seen: set[str] = set()
    if embeddings_config:
        try:
            vectors = await embed_texts(embeddings_config, [question], org_id=org_id, query=True)
            semantic = await semantic_search_segments(
                db, org_id, vectors[0], limit=limit, meeting_id=meeting_id, visible_ids=visible_ids
            )
            for item in semantic:
                if item["segment_id"] not in seen:
                    seen.add(item["segment_id"])
                    results.append(item)
        except Exception as exc:
            log.warning("retrieval semantico fallo, uso keyword: %s", exc)
    keyword = await keyword_search_segments(
        db, org_id, question, limit=limit, meeting_id=meeting_id, visible_ids=visible_ids
    )
    for item in keyword:
        if item["segment_id"] not in seen:
            seen.add(item["segment_id"])
            results.append(item)
    return results[: limit + 4]
