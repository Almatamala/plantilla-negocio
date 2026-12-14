"""Migraciones del esquema al arrancar (Alembic).

Antes la API creaba las tablas con `Base.metadata.create_all` y después aplicaba a mano una lista de
`ALTER TABLE …` para las bases ya creadas. Eso tenía dos problemas: el arranque de cada instancia
serverless repetía decenas de DDL (y con ellas un lock de base) y no quedaba registro de qué versión
del esquema tenía cada base.

Ahora el esquema está versionado:

* `migrations/versions/0001_initial_schema.py` crea una base **nueva** tal como la describen los modelos.
* `migrations/versions/0002_legacy_upgrade.py` aplica a una base **existente** las columnas retiradas y
  agregadas, las conversiones de datos y los índices que antes se ejecutaban al arrancar.
* `alembic_version` dice en qué punto está la base, así el siguiente arranque solo aplica lo pendiente
  (normalmente nada) en vez de repetir todo el mantenimiento.

Una base creada antes de esta línea base no tiene `alembic_version`: en ese caso se la **marca** con la
línea base y después se corre lo pendiente, que es lo que la deja al día sin recrear tablas ni perder
datos. El lock de asesoramiento evita que dos instancias que arrancan a la vez (o dos cold starts)
migren en paralelo.
"""

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger("bosque.migrations")

BASE_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BASE_DIR / "migrations"
# Identificador de la línea base: la primera revisión del árbol de migraciones.
BASELINE_REVISION = "0001"
# El mismo lock de antes (`lifespan`): serializa el arranque de varias instancias.
STARTUP_LOCK_ID = 73190422


def alembic_config() -> Config:
    """Configuración de Alembic con las rutas resueltas desde `backend/`, sin depender del cwd."""
    config = Config(str(BASE_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _adopt_legacy_schema(engine: Engine) -> None:
    """Marca la línea base en una base anterior a Alembic, para no recrear sus tablas.

    Una base con tablas pero sin `alembic_version` existe desde antes de versionar el esquema: sus tablas
    ya están creadas y lo que falta es lo que aplica `0002` (columnas e índices). Marcarla con la línea
    base es lo que evita que `0001` intente crearlas de nuevo.
    """
    with engine.connect() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
    if "alembic_version" in tables or not ({"products", "orders"} & tables):
        return
    logger.info("Base sin control de versiones: se marca la línea base %s y se aplica lo pendiente.", BASELINE_REVISION)
    command.stamp(alembic_config(), BASELINE_REVISION)


def run_migrations(engine: Engine) -> None:
    """Lleva la base a `head` (crear si es nueva, adoptar y actualizar si es vieja)."""
    with engine.connect() as connection:
        connection.execute(text(f"SELECT pg_advisory_lock({STARTUP_LOCK_ID})"))
        connection.commit()
        try:
            _adopt_legacy_schema(engine)
            command.upgrade(alembic_config(), "head")
            logger.info("Esquema al día (revisión %s).", _current_revision(engine))
        finally:
            connection.execute(text(f"SELECT pg_advisory_unlock({STARTUP_LOCK_ID})"))
            connection.commit()
