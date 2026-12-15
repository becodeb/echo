import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from echo_api.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata



# Índices HNSW de pgvector creados por SQL crudo en 0001_initial.py y no
# declarados en los modelos. Sin este filtro, `alembic revision --autogenerate`
# generaba un `drop_index` de cada uno y la búsqueda semántica pasaba a escaneo
# secuencial sin ningún error. Con él, autogenerate los ignora y `alembic
# check` queda limpio (el CI lo corre).
_RAW_SQL_INDEXES = {"ix_segments_embedding", "ix_memory_entities_embedding"}


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "index" and name in _RAW_SQL_INDEXES)

def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        from echo_api.config import get_settings

        url = get_settings().database_url
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=target_metadata, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
