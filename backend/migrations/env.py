"""Entorno de Alembic: la URL sale de la misma configuración que la API.

No se usa `sqlalchemy.url` de `alembic.ini` a propósito: la base es una sola y la define
`DATABASE_URL` (o su valor por defecto), igual que `app/database.py`. Así `alembic upgrade head` desde
`backend/` y las migraciones automáticas que corre la API al arrancar apuntan siempre al mismo lugar.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app import models  # noqa: F401 — importa los modelos para registrar sus tablas en `Base.metadata`
from app.config import get_settings
from app.database import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    # `configparser` interpreta `%` como interpolación; en una contraseña de URL puede aparecer.
    return get_settings().database_url.replace("%", "%%")


def run_migrations_offline() -> None:
    """Genera el SQL sin conectarse (útil para revisar una migración antes de aplicarla)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
