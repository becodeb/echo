"""Mediciones de uso: qué pantallas y botones se usan (services/ui_usage.py)."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class UiEvent(Base):
    """Algo que pasó en la interfaz. Nunca lleva contenido ni quién fue: `person`
    es un código que no se puede volver a un usuario sin la clave del servidor."""

    __tablename__ = "ui_events"
    __table_args__ = (Index("ix_ui_events_at", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    person: Mapped[str] = mapped_column(String(16), nullable=False)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE")
    )
    # Rol en la sede; "becode" para las cuentas de Becode, que el reporte saltea.
    role: Mapped[str | None] = mapped_column(String(20))
    # mobile | desktop
    device: Mapped[str] = mapped_column(String(10), nullable=False)
    # Echo instalado como app, en vez de abierto en el navegador.
    installed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    session: Mapped[str] = mapped_column(String(36), nullable=False)
    # Número de pantalla dentro de la sesión: une lo que se vio con lo que se tocó.
    view: Mapped[int] = mapped_column(Integer, nullable=False)
    # page | leave | click | action | error
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    # Patrón, nunca la URL: /meetings/:id?tab=minutes
    page: Mapped[str] = mapped_column(String(80), nullable=False)
    # click: el botón. page: el botón que trajo. action: "POST /api/meetings/{meeting_id}/finish".
    target: Mapped[str | None] = mapped_column(String(160))
    from_page: Mapped[str | None] = mapped_column(String(80))
    # page: click | back | direct | auto
    via: Mapped[str | None] = mapped_column(String(10))
    # leave: tiempo a la vista. action: lo que tardó.
    ms: Mapped[int | None] = mapped_column(Integer)
    ok: Mapped[bool | None] = mapped_column(Boolean)
    # leave: los botones que llegaron a verse en pantalla.
    seen: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
