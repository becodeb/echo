"""Mediciones de uso: lo que manda la web y el reporte (services/ui_usage.py)."""
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user, rate_limit
from ..models import Notification, OrganizationMember, UiEvent, User
from ..services import ui_usage

router = APIRouter(tags=["ui-usage"])

NOTICE_KIND = "announcement:mediciones_de_uso"
BATCHES_PER_MINUTE = 60
MAX_EVENTS = 200
MAX_SEEN = 400
MIN_TOKEN_CHARS = 32
DAY_MS = 24 * 3600 * 1000


class EventIn(BaseModel):
    kind: Literal["page", "leave", "click", "action", "error"]
    view: int = Field(ge=0, le=1_000_000)
    page: str = Field(max_length=200)
    target: str | None = Field(default=None, max_length=300)
    from_page: str | None = Field(default=None, max_length=200)
    via: Literal["click", "back", "direct", "auto"] | None = None
    ms: int | None = Field(default=None, ge=0, le=DAY_MS)
    ok: bool | None = None
    seen: list[str] | None = Field(default=None, max_length=MAX_SEEN)
    # Hace cuánto pasó: el reloj del dispositivo puede estar mal, el del servidor no.
    ago_ms: int = Field(ge=0, le=DAY_MS)


class BatchIn(BaseModel):
    session: uuid.UUID
    device: Literal["mobile", "desktop"]
    installed: bool = False
    events: list[EventIn] = Field(max_length=MAX_EVENTS)


def _target(event: EventIn) -> str | None:
    if event.kind == "action":
        return ui_usage.route_template(event.target)
    if event.kind == "error":
        # Solo el tipo ("TypeError"): el mensaje puede traer contenido.
        return event.target if event.target and event.target.isalpha() and len(event.target) <= 40 else "Error"
    return ui_usage.clean_control(event.target)


@router.post("/api/ui-events", status_code=204)
async def record(
    data: BatchIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    x_organization_id: str | None = Header(default=None),
) -> None:
    rate_limit(f"ui-events:{user.id}", BATCHES_PER_MINUTE)
    # Hasta que cierra el aviso no se guarda nada de esa persona (migración 0043).
    unaware = select(Notification.id).where(
        Notification.user_id == user.id, Notification.kind == NOTICE_KIND, Notification.read_at.is_(None)
    )
    if (await db.execute(unaware.limit(1))).first():
        return
    member = None
    try:
        org_id = uuid.UUID(x_organization_id or "")
    except ValueError:
        org_id = None
    if org_id:
        member = (
            await db.execute(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id == org_id, OrganizationMember.user_id == user.id
                )
            )
        ).scalar_one_or_none()
    now = datetime.now(UTC)
    common = {
        "person": ui_usage.person_code(user.id),
        "organization_id": member.organization_id if member else None,
        "role": ui_usage.STAFF_ROLE if user.is_superadmin else member.role if member else None,
        "device": data.device,
        "installed": data.installed,
        "session": str(data.session),
    }
    rows = []
    for event in data.events:
        page = ui_usage.clean_page(event.page)
        target = _target(event)
        if page is None or (event.kind in ("click", "action") and target is None):
            continue
        rows.append(
            {
                **common,
                "at": now - timedelta(milliseconds=event.ago_ms),
                "view": event.view,
                "kind": event.kind,
                "page": page,
                "target": target,
                "from_page": ui_usage.clean_page(event.from_page),
                "via": event.via,
                "ms": event.ms,
                "ok": event.ok,
                "seen": sorted({c for c in event.seen if ui_usage.clean_control(c)}) if event.seen else None,
            }
        )
    if rows:
        await db.execute(insert(UiEvent), rows)
        await db.commit()


async def can_read_report(
    request: Request,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(default=None),
) -> None:
    """La clave de solo lectura (USAGE_REPORT_TOKEN) o la sesión de un superadmin."""
    rate_limit(f"usage-report:{request.client.host if request.client else ''}", 30)
    expected = get_settings().usage_report_token
    given = (authorization or "").removeprefix("Bearer ").strip()
    if len(expected) >= MIN_TOKEN_CHARS and secrets.compare_digest(given.encode(), expected.encode()):
        return
    user = await get_current_user(request, db, authorization)
    if not user.is_superadmin:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontrado")


@router.get("/api/usage-report", dependencies=[Depends(can_read_report)])
async def usage_report(
    days: int = Query(default=30, ge=1, le=ui_usage.RETENTION_DAYS),
    org_id: uuid.UUID | None = None,
    include_staff: bool = False,
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await ui_usage.report(db, days, org_id, include_staff)
