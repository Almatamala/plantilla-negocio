"""Adopción de una base anterior a Alembic

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04

Antes de versionar el esquema, la API mantenía al día las bases ya creadas ejecutando al arrancar una
lista idempotente de `ALTER TABLE …`/`DROP …` (columnas retiradas, columnas agregadas, conversiones de
datos e índices). Esa lista sigue viviendo en `app/schema.py` porque no cambia: acá se aplica **una sola
vez**, así que el arranque deja de repetir decenas de DDL en cada instancia.

Una base nueva ya viene completa desde `0001` y esta revisión no le hace nada (todas las sentencias son
`IF [NOT] EXISTS` o `UPDATE` sin filas). Una base creada antes de Alembic se marca con la línea base
(`app/migrate.py`) y entra acá, donde sí tiene trabajo pendiente.

No hay `downgrade`: estas sentencias retiran columnas y convierten datos históricos; volver atrás
requiere restaurar un respaldo, no re-ejecutar DDL.
"""

from typing import Sequence, Union

from alembic import op

from app.schema import LEGACY_UPGRADE_STATEMENTS

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # La lista usa `IF [NOT] EXISTS`, `TIMESTAMPTZ` y `ALTER COLUMN … SET DEFAULT`: es PostgreSQL.
    if op.get_bind().dialect.name != "postgresql":
        return
    for statement in LEGACY_UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    pass
