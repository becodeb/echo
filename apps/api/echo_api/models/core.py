"""Usuarios, organizaciones, membresías, invitaciones, refresh tokens."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, PKMixin, SoftDeleteMixin, TimestampMixin

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_MEMBER = "member"
ROLE_VIEWER = "viewer"
ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_MEMBER, ROLE_VIEWER)


class User(PKMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    # Nulo cuando la cuenta se creó con Google y nunca definió contraseña.
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "sub" de Google: identificador estable de la cuenta; no cambia aunque
    # el usuario cambie de email.
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    avatar_color: Mapped[str] = mapped_column(String(16), default="#6366f1")
    # Foto de la cuenta de Google (se refresca en cada login); sin foto, iniciales.
    avatar_url: Mapped[str | None] = mapped_column(String(600))
    job_title: Mapped[str | None] = mapped_column(String(200))
    locale: Mapped[str] = mapped_column(String(10), default="es")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Superadmin de la instalación, no de una organización: ve todas las
    # organizaciones y les configura la IA. Se otorga por SUPERADMIN_EMAILS,
    # nunca desde la propia app.
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Plan individual que paga esta persona (models/billing.py), aunque esté
    # dentro de un colegio. "base" = no paga nada.
    plan: Mapped[str] = mapped_column(String(30), default="base", server_default="base", nullable=False)
    # Topes propios que pisan los del plan; los pone un superadmin.
    limits: Mapped[dict | None] = mapped_column(JSONB)
    # Cuándo eligió "No volver a mostrar" en la invitación a grabar su voz.
    # Hasta entonces, a quien no tiene muestra le aparece en cada entrada.
    voice_prompt_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Rayas del formulario en las actas que hace ("con" / "sin"); sin dato, las
    # de la sede. Se estampa en cada acta al generarla (Mi cuenta → Mis actas).
    acta_lines: Mapped[str | None] = mapped_column(String(3))
    # "Grabar ya": en el inicio ve un botón rojo que graba con un toque, sin
    # armar la reunión antes (routers/meetings.py, `quick`). Se habilita a mano.
    quick_record: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)

    memberships: Mapped[list["OrganizationMember"]] = relationship(back_populates="user")


class Organization(PKMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    # Membrete del acta impresa: institución, líneas de encabezado, dirección,
    # contacto, título y logo como data URL. La forma la define el router.
    letterhead: Mapped[dict | None] = mapped_column(JSONB)
    # Quién se une solo, sin invitación: dominios ("northfield.edu.ar") o
    # emails exactos. Lo edita un superadmin, nunca la propia organización
    # (podría reclamar "gmail.com"). Ver services/org_join.py.
    join_rules: Mapped[list | None] = mapped_column(JSONB)
    # Plan de la organización (models/billing.py): base | institucion | cortesia.
    plan: Mapped[str] = mapped_column(String(30), default="base", server_default="base", nullable=False)
    # Cuenta individual: la organización personal de una sola persona que se
    # registró sin colegio.
    is_personal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # Qué secciones muestra el menú: "colegio" (familias, reportes), "empresa"
    # (proyectos) o "ambas". Sólo cambia lo que se ve; los datos no se tocan.
    menu_mode: Mapped[str] = mapped_column(String(20), default="ambas", server_default="ambas", nullable=False)
    # Topes propios que pisan los del plan; los pone un superadmin.
    limits: Mapped[dict | None] = mapped_column(JSONB)

    members: Mapped[list["OrganizationMember"]] = relationship(back_populates="organization")


class OrganizationMember(PKMixin, TimestampMixin, Base):
    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_org_member"),
        Index("ix_org_members_org", "organization_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(20), default=ROLE_MEMBER, nullable=False)
    # Puesto que eligió quien administra la sede (DOE, docente, directivo...;
    # services/positions.py). Se guarda porque DOE y docente dan los mismos
    # permisos y no se pueden deducir. Nulo = nadie lo eligió todavía. Un
    # puesto propio de la sede (CustomPosition) se guarda con su id.
    position: Mapped[str | None] = mapped_column(String(40))
    # Con esto se firma el enlace de la Agenda para Google Calendar, iPhone u
    # Outlook (routers/agenda.py). Nulo = no lo conectó; cambiarla corta el viejo.
    calendar_key: Mapped[str | None] = mapped_column(String(24))

    organization: Mapped["Organization"] = relationship(back_populates="members")
    user: Mapped["User"] = relationship(back_populates="memberships")


class CustomPosition(PKMixin, TimestampMixin, Base):
    """Puesto que arma quien administra la sede ("Adviser", "Tutora"...).

    Se traduce igual que los fijos de services/positions.py (rol de sede +
    acceso en los niveles elegidos + grupo interno) y suma un permiso: ver las
    reuniones no privadas de los integrantes de `watch_group_ids`.
    """

    __tablename__ = "custom_positions"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_custom_position_name"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    description: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # "total" (todo el nivel) o "limitado" (lo suyo) en cada nivel elegido.
    access: Mapped[str] = mapped_column(String(20), default="limitado", server_default="limitado", nullable=False)
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("internal_groups.id", ondelete="SET NULL")
    )
    watch_group_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, server_default="{}", nullable=False
    )


# Niveles educativos. Fijos para toda la instalación: son los del sistema
# educativo, no algo que cada colegio invente.
LEVELS = ("inicial", "primaria", "secundaria")

# Acceso de una persona a un nivel. Sin fila = nulo: no ve nada del nivel
# salvo lo que creó o le compartieron.
#   total:     ve todas las reuniones del nivel (dirección).
#   adviser:   lo suyo + las reuniones del nivel que crearon limitado o tutor.
#   direccion: directivo: lo suyo (lo que creó, donde estuvo, compartido,
#              sus familias) y asigna limitado/tutor/nulo en el nivel.
#   limitado:  el DOE: ve solo lo propio y lo compartido, y puede crear reuniones ahí.
#   tutor:     igual que limitado.
# Es un string sin restricción en la base: sumar uno no pide migración.
LEVEL_ACCESS = ("total", "adviser", "direccion", "limitado", "tutor")


class MemberLevelAccess(PKMixin, TimestampMixin, Base):
    """Qué ve una persona de cada nivel de una organización (sede)."""

    __tablename__ = "member_level_access"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", "level", name="uq_member_level_access"),
        Index("ix_member_level_access_org_user", "organization_id", "user_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False)
    access: Mapped[str] = mapped_column(String(20), nullable=False)


class OrganizationInvite(PKMixin, TimestampMixin, Base):
    __tablename__ = "organization_invites"
    __table_args__ = (Index("ix_org_invites_org", "organization_id"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(20), default=ROLE_MEMBER)
    token: Mapped[str] = mapped_column(String(96), unique=True, index=True, nullable=False)
    invited_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordReset(PKMixin, TimestampMixin, Base):
    """"Olvidé mi contraseña": link de un solo uso que vence en una hora."""

    __tablename__ = "password_resets"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RefreshToken(PKMixin, TimestampMixin, Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_user", "user_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(400))
