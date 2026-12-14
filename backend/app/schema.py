"""Sentencias de **actualización del esquema** que ya existían cuando el proyecto no usaba migraciones.

`Base.metadata.create_all` crea tablas pero no altera las existentes, así que durante mucho tiempo la
API aplicaba al arrancar una lista idempotente de `ALTER TABLE …`/`DROP …` para que una base ya creada
quedara igual que una nueva. Ese mantenimiento **vive acá** desde que el esquema lo versiona Alembic
(`migrations/versions/0001_initial_schema.py` para una base nueva y `0002_legacy_upgrade.py` para
adoptar una base existente sin perder datos).

Las listas son datos puros (sin importar la aplicación) para que la migración pueda ejecutarlas tal
cual. **No se agregan sentencias nuevas acá**: un cambio de esquema va en una revisión de Alembic
(`alembic revision --autogenerate -m "…"`). Esta lista solo se conserva para las bases que se crearon
antes de la línea base.
"""

# Columnas retiradas (sellos artesanal/sustentable, días de anticipación y el «acepta bajo pedido»,
# que ahora es implícito de toda la tienda —D35—).
LEGACY_PRODUCT_COLUMNS = ("artisan_seal", "sustainable", "lead_time_days", "allow_backorder")

# Puntos de retiro (D16/D33), agenda por punto (D18), nombre de la franja y motivo de la fecha cerrada
# (D32) y la nota del pedido (D17).
AGENDA_COLUMNS = (
    "ALTER TABLE shipping_zones ADD COLUMN IF NOT EXISTS location TEXT",
    "ALTER TABLE shipping_zones DROP COLUMN IF EXISTS type",
    "ALTER TABLE shipping_zones DROP COLUMN IF EXISTS areas",
    "ALTER TABLE shipping_zones DROP COLUMN IF EXISTS schedule",
    "ALTER TABLE time_slots ADD COLUMN IF NOT EXISTS zone_id VARCHAR(36) REFERENCES shipping_zones(id) ON DELETE CASCADE",
    "ALTER TABLE time_slots ADD COLUMN IF NOT EXISTS weekdays JSON NOT NULL DEFAULT '[]'",
    "ALTER TABLE time_slots DROP COLUMN IF EXISTS label",
    "DROP TABLE IF EXISTS closed_weekdays",
    "ALTER TABLE closed_days DROP COLUMN IF EXISTS reason",
    "DELETE FROM time_slots WHERE zone_id IS NULL",
    "ALTER TABLE orders DROP COLUMN IF EXISTS notes",
    "ALTER TABLE orders DROP COLUMN IF EXISTS fulfillment",
)

# Contenido retirado del catálogo (D22): campos SEO, SKU, variantes y páginas editables.
RETIRED_CATALOG_OBJECTS = (
    "ALTER TABLE order_items DROP COLUMN IF EXISTS variant_id",
    "DROP TABLE IF EXISTS product_variants",
    "ALTER TABLE products DROP COLUMN IF EXISTS sku",
    "ALTER TABLE products DROP COLUMN IF EXISTS seo_title",
    "ALTER TABLE products DROP COLUMN IF EXISTS seo_description",
    "DROP TABLE IF EXISTS pages",
)

# Confirmación de cuenta por correo (D14). `email_verified` entra con DEFAULT TRUE para que las cuentas
# ya creadas queden confirmadas y solo las nuevas pidan el código de 6 dígitos.
PROFILE_VERIFICATION_COLUMNS = (
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE profiles ALTER COLUMN email_verified SET DEFAULT FALSE",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS verification_code_hash VARCHAR(255)",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS verification_expires_at TIMESTAMPTZ",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS verification_sent_at TIMESTAMPTZ",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS verification_sends INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS verification_attempts INTEGER NOT NULL DEFAULT 0",
)

# Contenido de la tienda (D29/D38/D47-D53): paleta, imágenes del hero y la historia y textos del editor.
STORE_CONTENT_COLUMNS = (
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS theme_colors JSON",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS hero_image VARCHAR(500)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS hero_logo VARCHAR(500)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS hero_logo_shape VARCHAR(20)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS hero_image_position VARCHAR(20)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS hero_eyebrow VARCHAR(160)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS story_eyebrow VARCHAR(160)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS story_image VARCHAR(500)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS footer_location VARCHAR(160)",
    "ALTER TABLE store_settings ADD COLUMN IF NOT EXISTS footer_tagline TEXT",
)

# Ajustes retirados de `store_settings` (D26/D30/D34/D53/D54).
RETIRED_STORE_SETTINGS_COLUMNS = (
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS products_per_page",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS instagram_embed_url",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS bank_account_info",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS story_image_side",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_1_title",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_1_text",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_2_title",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_2_text",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_3_title",
    "ALTER TABLE store_settings DROP COLUMN IF EXISTS benefit_3_text",
)

# Días de preparación del producto (D35) y retiro de la reserva de stock (`orders.expires_at`).
ORDER_PREPARATION_COLUMNS = (
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS preparation_days INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE orders DROP COLUMN IF EXISTS expires_at",
)

# Estados retirados del producto (D36) y del pedido (D37): se convierten a los vigentes.
PRODUCT_STATUS_STATEMENTS = (
    "UPDATE products SET status = 'active' WHERE status NOT IN ('active', 'inactive')",
)

ORDER_STATUS_STATEMENTS = (
    "UPDATE orders SET status = 'pending' WHERE status IN ('paid', 'preparing')",
)

# Dirección de envío predeterminada del cliente (D44).
PROFILE_ADDRESS_COLUMNS = (
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS address VARCHAR(200)",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS region VARCHAR(120)",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS city VARCHAR(120)",
)

# Cuenta del feed de Instagram (D30): una demo sembrada por API no depende de `INSTAGRAM_USER_ID`.
INSTAGRAM_CREDENTIALS_COLUMNS = (
    "ALTER TABLE instagram_token ADD COLUMN IF NOT EXISTS user_id VARCHAR(64)",
)

# Entrega del pedido (D44): `pickup` o `delivery` con dirección y tarifa.
ORDER_DELIVERY_COLUMNS = (
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivery_method VARCHAR(20) NOT NULL DEFAULT 'pickup'",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_address VARCHAR(200)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_region VARCHAR(120)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_city VARCHAR(120)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_fee INTEGER NOT NULL DEFAULT 0",
)

# Índices de las columnas por las que más se consulta (A61). PostgreSQL solo indexa la PRIMARY KEY y los
# `UNIQUE`: declarar una `ForeignKey` en SQLAlchemy **no** crea índice en la columna hija. Los mismos
# índices están declarados en `models.py` (para que una base nueva los traiga desde `create_all` y desde
# la línea base de Alembic); esta lista los agrega a las bases que ya existían. `IF NOT EXISTS` los hace
# idempotentes, así que una base ya creada queda igual que una nueva (en una tabla ya grande convendría
# `CREATE INDEX CONCURRENTLY`, que no puede correr dentro de una transacción).
PERFORMANCE_INDEXES = (
    # Lo que sale en cada carga del panel: `SELECT … FROM order_items WHERE order_id IN (…)`.
    "CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items (order_id)",
    # Comentarios de una ficha: filtro por producto y estado, ordenados del más nuevo al más viejo.
    "CREATE INDEX IF NOT EXISTS idx_reviews_product_status_created ON reviews (product_id, status, created_at DESC)",
    # Moderación y listado público sin producto: filtro por estado y orden por fecha.
    "CREATE INDEX IF NOT EXISTS idx_reviews_status_created ON reviews (status, created_at DESC)",
    # Todos los listados de pedidos ordenan por la fecha de creación.
    "CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders (created_at DESC)",
    # Listado del panel: filtra por estado y ordena por fecha (solo los pedidos abiertos, D43).
    "CREATE INDEX IF NOT EXISTS idx_orders_status_created_at ON orders (status, created_at)",
    # Cuenta del cliente: sus pedidos (`GET /api/orders/me`).
    "CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders (customer_id)",
    # Catálogo: `WHERE status = 'active' ORDER BY created_at DESC` y el filtro por categoría.
    "CREATE INDEX IF NOT EXISTS idx_products_status_created_at ON products (status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_products_category_id ON products (category_id)",
    # Agenda del checkout: las franjas de un punto (`GET /api/time-slots?zone_id=`).
    "CREATE INDEX IF NOT EXISTS idx_time_slots_zone_id ON time_slots (zone_id)",
    # Zona de envío por comuna: el checkout busca una por país/región/ciudad (D44).
    "CREATE INDEX IF NOT EXISTS idx_delivery_zones_place ON delivery_zones (country, region, city)",
    # Unidades vendidas de cada producto (los «más vendidos» de la vitrina, D54).
    "CREATE INDEX IF NOT EXISTS idx_order_items_product_id ON order_items (product_id)",
)

# Todo el mantenimiento de una base **anterior** a la línea base, en una sola lista ordenada: columnas
# retiradas, columnas nuevas, conversiones de datos e índices. El orden importa (primero la columna que
# apunta a una tabla que se va a eliminar).
LEGACY_UPGRADE_STATEMENTS = (
    *(f"ALTER TABLE products DROP COLUMN IF EXISTS {column}" for column in LEGACY_PRODUCT_COLUMNS),
    *PROFILE_VERIFICATION_COLUMNS,
    *STORE_CONTENT_COLUMNS,
    *AGENDA_COLUMNS,
    *RETIRED_CATALOG_OBJECTS,
    *RETIRED_STORE_SETTINGS_COLUMNS,
    *ORDER_PREPARATION_COLUMNS,
    *PRODUCT_STATUS_STATEMENTS,
    *ORDER_STATUS_STATEMENTS,
    *PROFILE_ADDRESS_COLUMNS,
    *ORDER_DELIVERY_COLUMNS,
    *INSTAGRAM_CREDENTIALS_COLUMNS,
    *PERFORMANCE_INDEXES,
)
