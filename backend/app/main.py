import asyncio
import logging
import os
import secrets
import uuid
from datetime import date, datetime, time, timedelta, timezone
from contextlib import asynccontextmanager, suppress
from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from jwt import decode as jwt_decode, encode as jwt_encode
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
import bcrypt
from authlib.integrations.httpx_client import OAuth2Client
from . import instagram
from .config import get_settings
from .database import Base, engine, get_db
from .emails import send_order_confirmation, send_verification_code
from .migrate import run_migrations
from .models import Category, ClosedDay, DeliveryZone, Order, OrderItem, Product, Profile, Review, ShippingZone, StoreSettings, TimeSlot
from .schemas import CategoryIn, CategoryOut, ClosedDayIn, ClosedDayOut, DeliveryZoneIn, DeliveryZoneOut, DeliveryZonePatch, HighlightsOut, InstagramFeedOut, InstagramTokenIn, InstagramTokenStatusOut, LoginIn, OrderIn, OrderOut, OrderStatusPatch, ProductIn, ProductOut, ProfileOut, ProfilePatch, RegisterIn, ReportOut, ReportPlaceOut, ReportProductOut, ReportSlotOut, ReportTotalsOut, ReportWeekdayOut, ResendCodeIn, ReviewIn, ReviewOut, ReviewStatusPatch, SettingsIn, SettingsOut, ShippingZoneIn, ShippingZoneOut, ShippingZonePatch, TimeSlotIn, TimeSlotOut, TimeSlotPatch, VerifyEmailIn

settings = get_settings()
logger = logging.getLogger("bosque.main")

UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Imágenes del panel (portada, logo, historia y fotos de producto): se aceptan solo formatos de imagen y
# un tope de tamaño. Lo que se guarda se sirve tal cual desde `/uploads`, así que un archivo con
# extensión de imagen pero contenido HTML/JS quedaría ejecutable en el dominio de la tienda.
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

SESSION_MAX_AGE_DAYS = 30
GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"


def google_client() -> OAuth2Client:
    return OAuth2Client(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        redirect_uri=settings.google_redirect_uri,
        scope="openid email profile",
    )


VERIFICATION_TTL_MINUTES = 15
VERIFICATION_RESEND_SECONDS = 60
VERIFICATION_MAX_SENDS = 4  # envío inicial + 3 reenvíos
VERIFICATION_MAX_ATTEMPTS = 5


@asynccontextmanager
async def lifespan(_: FastAPI):
    # El esquema lo versiona Alembic (`app/migrate.py`): en PostgreSQL se lleva la base a `head` al
    # arrancar —crear si es nueva, adoptar y actualizar si es vieja— y el lock de `run_migrations` evita
    # que dos instancias que arrancan a la vez migren en paralelo. En SQLite (pruebas) se crea desde los
    # modelos, así la suite no depende de Alembic ni de un archivo de base.
    if engine.dialect.name == "postgresql":
        await asyncio.to_thread(run_migrations, engine)
    else:
        Base.metadata.create_all(bind=engine)
    # Renovación automática del token de Instagram (D30): la tarea revisa cada pocas horas y renueva el
    # token de 60 días antes de que venza. Se cancela al apagar para no dejar nada colgado.
    refresh_task = asyncio.create_task(instagram.refresh_loop(lambda: Session(engine)))
    try:
        yield
    finally:
        refresh_task.cancel()
        with suppress(asyncio.CancelledError):
            await refresh_task


app = FastAPI(title="BOSQUE API", version="2.0.0", lifespan=lifespan)


class StripServicePrefix:
    """Vercel Services entrega las peticiones como `/api/backend/...`.

    El `request.path` de `vercel.json` debería quitarlo antes de llegar al código, pero cuando la
    plataforma no lo aplica la app ve el prefijo y todas las rutas responden 404. El middleware lo
    quita solo si está presente, así que es inocuo si el transform sí actúa.
    """

    prefix = "/api/backend"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            path = scope.get("path", "")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                inner = path[len(self.prefix):] or "/"
                scope = dict(scope)
                scope["path"] = inner
                scope["raw_path"] = inner.encode()
                scope["root_path"] = self.prefix + scope.get("root_path", "")
        await self.app(scope, receive, send)


app.add_middleware(StripServicePrefix)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

# Solo los productos `active` son visibles en la tienda; los `inactive` quedan para el panel.
PUBLIC_STATUSES = ["active"]

# Estados que **no** suman dinero: el panel muestra `refunded` como Cancelado, así que los dos quedan
# fuera de las ventas, igual que en las tarjetas de Reportes y en los «más vendidos» de la vitrina.
REPORT_NOT_SALES = ("cancelled", "refunded")

# País donde reparten las zonas de envío (D44): el checkout solo despacha dentro de Chile, así que la
# búsqueda de la zona filtra también por país y no se cruza con una zona de otro país.
DELIVERY_COUNTRY = "Chile"


def google_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret and settings.google_redirect_uri)


def session_token(profile) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    payload = {"sub": profile.id, "role": profile.role, "iat": now, "exp": now + SESSION_MAX_AGE_DAYS * 86400}
    return jwt_encode(payload, settings.auth_jwt_secret, algorithm="HS256")


def verify_session_token(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        return jwt_decode(token, settings.auth_jwt_secret, algorithms=["HS256"])
    except Exception:
        return None


def bearer_token(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def is_expired(moment: datetime | None) -> bool:
    """Compara fechas sin importar si la base las devuelve con o sin zona horaria."""
    if not moment:
        return True
    reference = now_utc().replace(tzinfo=None) if moment.tzinfo is None else now_utc()
    return moment < reference


def seconds_since(moment: datetime | None) -> float | None:
    if not moment:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (now_utc() - moment).total_seconds()


def generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(code: str) -> str:
    return bcrypt.hashpw(code.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verification_required() -> bool:
    """Solo se exige confirmar el correo si hay proveedor de correo configurado (Resend)."""
    return settings.email_verification_enabled


def start_email_verification(profile: Profile, db: Session, background: BackgroundTasks) -> bool:
    """Genera un código nuevo, lo guarda hasheado y **encola** el correo de confirmación.

    El envío va en segundo plano (`BackgroundTasks`): antes el registro y el reenvío esperaban a Resend
    dentro de la request (hasta 10 s por el timeout de `send_email`). El valor de retorno dice si el
    correo quedó **encolado** —hay proveedor configurado—, no si ya salió.
    """
    code = generate_verification_code()
    profile.verification_code_hash = hash_code(code)
    profile.verification_expires_at = now_utc() + timedelta(minutes=VERIFICATION_TTL_MINUTES)
    profile.verification_sent_at = now_utc()
    profile.verification_sends = (profile.verification_sends or 0) + 1
    profile.verification_attempts = 0
    db.commit()
    if not settings.email_verification_enabled:
        return False
    background.add_task(
        send_verification_code,
        to=profile.email,
        name=profile.name or "",
        code=code,
        store_name=settings.store_name,
        store_url=settings.store_url,
        api_key=settings.resend_api_key,
        sender=settings.resend_email_from,
        api_url=settings.resend_api_url,
    )
    return True


def require_admin(
    x_admin_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    if x_admin_token == settings.api_admin_token:
        return
    payload = verify_session_token(bearer_token(authorization))
    if payload and payload.get("role") == "admin":
        return
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token de administrador inválido.")


def commit(db: Session, entity):
    try:
        db.add(entity); db.commit(); db.refresh(entity)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ya existe un registro con ese identificador único.") from error
    return entity


def find_or_404(db: Session, model, entity_id: str):
    item = db.get(model, entity_id)
    if not item:
        raise HTTPException(status_code=404, detail="Registro no encontrado.")
    return item


def order_out(order: Order) -> OrderOut:
    data = OrderOut.model_validate(order)
    data.time_slot_label = f"{order.time_slot.start_time}–{order.time_slot.end_time}" if order.time_slot else None
    data.shipping_zone_name = order.shipping_zone.name if order.shipping_zone else None
    return data


def order_notification(order: Order, out: OrderOut, store_email: str) -> dict:
    """Arma el correo del pedido nuevo **dentro de la request**, con datos planos.

    El envío se agenda como tarea de fondo, así que el payload se arma acá, con la sesión todavía abierta:
    la tarea no toca la base ni el ORM, solo manda el correo. La tienda usa el correo de contacto de
    `store_settings`; el cliente, el que dejó en el checkout.
    """
    place = (
        "Envío a domicilio: " + ", ".join(filter(None, [order.shipping_address, order.shipping_city, order.shipping_region]))
        if order.delivery_method == "delivery"
        else (out.shipping_zone_name or order.location or "")
    )
    return dict(
        order_id=order.id[:8].upper(),
        customer_name=order.customer_name or "",
        customer_phone=order.customer_phone or "",
        customer_email=order.customer_email or "",
        items=[{"name": item.name, "quantity": item.quantity, "unit_price": item.unit_price} for item in order.items],
        total=order.total,
        scheduled_date=order.scheduled_date.isoformat() if order.scheduled_date else "",
        time_slot=out.time_slot_label or "",
        place=place,
        payment_method=order.payment_method or "",
        store_name=settings.store_name,
        store_url=settings.store_url,
        store_email=store_email,
        api_key=settings.resend_api_key,
        sender=settings.resend_email_from,
        api_url=settings.resend_api_url,
    )


def notify_order_created(notification: dict) -> None:
    """Envía la confirmación del pedido en **segundo plano** (la agenda `POST /api/orders`).

    Es de **mejor esfuerzo**: sin Resend configurado se omite (queda en el log) y cualquier fallo se
    registra, pero nunca tumba el registro del pedido ni la respuesta (el pedido ya está guardado).
    """
    try:
        send_order_confirmation(**notification)
    except Exception:  # noqa: BLE001 — un correo caído no puede tumbar la compra
        logger.exception("No se pudo enviar la confirmación del pedido %s", notification.get("order_id"))


@app.get("/health")
def health() -> dict[str, str]: return {"status": "ok"}


# ── Autenticación (Google OAuth + sesión JWT) ───────────────────────────────

@app.get("/api/auth/google/authorize")
def google_authorize():
    if not google_configured():
        raise HTTPException(status_code=503, detail="El login con Google no está configurado (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET y GOOGLE_REDIRECT_URI).")
    state = jwt_encode(
        {"state": uuid.uuid4().hex, "exp": int(datetime.now(timezone.utc).timestamp()) + 600},
        settings.auth_jwt_secret,
        algorithm="HS256",
    )
    url, _ = google_client().create_authorization_url(GOOGLE_AUTHORIZE_URL, state=state)
    return {"url": url}


@app.get("/api/auth/google/callback")
def google_callback(code: str, state: str | None = None, db: Session = Depends(get_db)):
    if not google_configured():
        raise HTTPException(status_code=503, detail="El login con Google no está configurado (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET y GOOGLE_REDIRECT_URI).")
    if not state or not verify_session_token(state):
        raise HTTPException(status_code=400, detail="Parámetro de seguridad inválido. Intenta iniciar sesión nuevamente.")
    try:
        client = google_client()
        client.fetch_token(
            GOOGLE_TOKEN_URL,
            authorization_response=f"{settings.google_redirect_uri}?code={code}&state={state}",
        )
        userinfo = client.get(GOOGLE_USERINFO_URL).json()
    except Exception as error:
        raise HTTPException(status_code=400, detail="No se pudo validar el código de Google. Intenta nuevamente.") from error
    email = (userinfo.get("email") or "").strip().lower()
    if not email or not userinfo.get("email_verified"):
        raise HTTPException(status_code=403, detail="La cuenta de Google no tiene un correo verificado.")
    profile = db.scalar(select(Profile).where(Profile.email == email))
    if profile is None:
        role = "admin" if email in settings.admin_email_list else "customer"
        profile = Profile(email=email, name=userinfo.get("name"), google_sub=userinfo.get("sub"), role=role, email_verified=True)
        db.add(profile)
        db.commit()
        db.refresh(profile)
    else:
        if email in settings.admin_email_list:
            profile.role = "admin"
        if userinfo.get("name"):
            profile.name = userinfo.get("name")
        if userinfo.get("sub"):
            profile.google_sub = userinfo.get("sub")
        db.commit()
        db.refresh(profile)
    return {"token": session_token(profile), "user": ProfileOut.model_validate(profile)}


@app.post("/api/auth/register", status_code=201)
def register(payload: RegisterIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if db.scalar(select(Profile).where(Profile.email == email)):
        raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo.")
    role = "admin" if email in settings.admin_email_list else "customer"
    needs_verification = verification_required()
    profile = Profile(
        email=email,
        name=payload.name.strip(),
        password_hash=hash_password(payload.password),
        role=role,
        email_verified=not needs_verification,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    if not needs_verification:
        # Sin proveedor de correo configurado no hay forma de verificar: la cuenta entra
        # activa para no dejar la tienda sin acceso (D14).
        return {
            "token": session_token(profile),
            "user": ProfileOut.model_validate(profile),
            "verification_required": False,
            "message": "Cuenta creada. La confirmación por correo está desactivada (falta configurar Resend).",
        }
    sent = start_email_verification(profile, db, background)
    return {
        "verification_required": True,
        "email": profile.email,
        "sent": sent,
        "message": (
            f"Te enviamos un código de 6 dígitos a {profile.email}."
            if sent
            else "Creamos tu cuenta, pero no pudimos enviar el correo de confirmación. Pide un código nuevo en unos minutos."
        ),
    }


@app.post("/api/auth/verify-email")
def verify_email(payload: VerifyEmailIn, db: Session = Depends(get_db)):
    """Confirma la cuenta con el código temporal de 6 dígitos y emite la sesión."""
    profile = db.scalar(select(Profile).where(Profile.email == payload.email.strip().lower()))
    invalid = HTTPException(status_code=400, detail="El código es incorrecto o ya venció. Pide uno nuevo.")
    if not profile or not profile.verification_code_hash:
        raise invalid
    if profile.email_verified:
        return {"token": session_token(profile), "user": ProfileOut.model_validate(profile)}
    if (profile.verification_attempts or 0) >= VERIFICATION_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Demasiados intentos con este código. Pide uno nuevo.")
    if is_expired(profile.verification_expires_at):
        raise invalid
    if not verify_password(payload.code, profile.verification_code_hash):
        profile.verification_attempts = (profile.verification_attempts or 0) + 1
        db.commit()
        raise invalid
    profile.email_verified = True
    profile.verification_code_hash = None
    profile.verification_expires_at = None
    profile.verification_attempts = 0
    db.commit()
    db.refresh(profile)
    return {"token": session_token(profile), "user": ProfileOut.model_validate(profile)}


@app.post("/api/auth/resend-code")
def resend_code(payload: ResendCodeIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Reenvía el código (máx. 3 reenvíos y con una espera mínima entre envíos)."""
    profile = db.scalar(select(Profile).where(Profile.email == payload.email.strip().lower()))
    generic = {"ok": True, "message": "Si el correo está registrado, te enviamos un código nuevo."}
    if not profile or profile.email_verified or not verification_required():
        return generic
    elapsed = seconds_since(profile.verification_sent_at)
    if elapsed is not None and elapsed < VERIFICATION_RESEND_SECONDS:
        wait = int(VERIFICATION_RESEND_SECONDS - elapsed) + 1
        raise HTTPException(status_code=429, detail=f"Espera {wait} segundos antes de pedir otro código.")
    if (profile.verification_sends or 0) >= VERIFICATION_MAX_SENDS:
        raise HTTPException(status_code=429, detail="Alcanzaste el máximo de códigos. Escríbenos por WhatsApp y te ayudamos.")
    sent = start_email_verification(profile, db, background)
    return {**generic, "sent": sent}


@app.post("/api/auth/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    profile = db.scalar(select(Profile).where(Profile.email == email))
    if not profile or not profile.password_hash or not verify_password(payload.password, profile.password_hash):
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
    if not profile.email_verified and verification_required():
        raise HTTPException(status_code=403, detail="Tu correo aún no está confirmado. Revisa el código que te enviamos.")
    return {"token": session_token(profile), "user": ProfileOut.model_validate(profile)}


@app.get("/api/auth/me")
def auth_me(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    payload = verify_session_token(bearer_token(authorization))
    if not payload:
        raise HTTPException(status_code=401, detail="Sesión no válida o expirada.")
    profile = db.get(Profile, payload.get("sub"))
    if not profile:
        raise HTTPException(status_code=401, detail="Sesión no válida o expirada.")
    return ProfileOut.model_validate(profile)


@app.patch("/api/auth/me")
def update_me(payload: ProfilePatch, authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    session = verify_session_token(bearer_token(authorization))
    if not session:
        raise HTTPException(status_code=401, detail="Sesión no válida o expirada.")
    profile = db.get(Profile, session.get("sub"))
    if not profile:
        raise HTTPException(status_code=401, detail="Sesión no válida o expirada.")
    if payload.name is not None:
        profile.name = payload.name.strip() or None
    if payload.phone is not None:
        profile.phone = payload.phone.strip() or None
    db.commit()
    db.refresh(profile)
    return ProfileOut.model_validate(profile)


# ── Catálogo ────────────────────────────────────────────────────────────────

@app.get("/api/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)): return db.scalars(select(Category).order_by(Category.name)).all()


@app.post("/api/categories", response_model=CategoryOut, status_code=201, dependencies=[Depends(require_admin)])
def create_category(payload: CategoryIn, db: Session = Depends(get_db)): return commit(db, Category(**payload.model_dump()))


@app.put("/api/categories/{category_id}", response_model=CategoryOut, dependencies=[Depends(require_admin)])
def update_category(category_id: str, payload: CategoryIn, db: Session = Depends(get_db)):
    category = find_or_404(db, Category, category_id)
    for field, value in payload.model_dump().items():
        setattr(category, field, value)
    return commit(db, category)


@app.delete("/api/categories/{category_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_category(category_id: str, db: Session = Depends(get_db)):
    """Elimina la categoría; sus productos quedan «Sin categoría» (category_id = NULL)."""
    category = find_or_404(db, Category, category_id)
    # Un solo UPDATE en vez de cargar los productos de la categoría para anularlos uno por uno. La FK
    # ya declara `ON DELETE SET NULL`, pero la anulación explícita deja el catálogo al día sin depender
    # de que la base aplique la regla.
    db.execute(update(Product).where(Product.category_id == category_id).values(category_id=None))
    db.delete(category)
    db.commit()
    return Response(status_code=204)


@app.get("/api/products", response_model=list[ProductOut])
def list_products(include_inactive: bool = False, db: Session = Depends(get_db)):
    """Catálogo. Por defecto solo lo visible en la tienda (`active`); el panel pide `include_inactive=true`."""
    query = select(Product).order_by(Product.created_at.desc())
    if not include_inactive:
        query = query.where(Product.status.in_(PUBLIC_STATUSES))
    return db.scalars(query).all()


# Cuántos productos muestra cada grupo de la vitrina (D54): cuatro recientes y cuatro más vendidos.
HIGHLIGHTS_PER_GROUP = 4

# Unidades vendidas de un producto: suma de `order_items.quantity` de los pedidos que **sí** son venta
# (los cancelados y reembolsados no cuentan, igual que en los reportes). Es una subconsulta correlacionada
# para poder ordenar el catálogo por ella sin bajar todos los pedidos al servidor web.
SOLD_UNITS = (
    select(func.coalesce(func.sum(OrderItem.quantity), 0))
    .select_from(OrderItem)
    .join(Order, OrderItem.order_id == Order.id)
    .where(OrderItem.product_id == Product.id, Order.status.notin_(REPORT_NOT_SALES))
    .correlate(Product)
    .scalar_subquery()
)


@app.get("/api/products/highlights", response_model=HighlightsOut)
def product_highlights(db: Session = Depends(get_db)):
    """Los cuatro productos **más recientes** y los cuatro **más vendidos** (D54), para la vitrina.

    Los dos grupos son la misma consulta sobre el catálogo **visible** (`active`): el grupo de recientes
    ordena por `created_at` y el de más vendidos por las unidades vendidas (y, a igualdad de ventas, por
    fecha de creación). Un producto sin ventas no queda fuera: entra con cero unidades, así que una tienda
    recién cargada —sin pedidos todavía— igual completa sus cuatro «más vendidos». Los dos grupos son
    independientes a propósito: un producto nuevo que además vende bien aparece en los dos.
    """
    visible = select(Product).where(Product.status.in_(PUBLIC_STATUSES))
    return HighlightsOut(
        new=db.scalars(visible.order_by(Product.created_at.desc()).limit(HIGHLIGHTS_PER_GROUP)).all(),
        best_sellers=db.scalars(visible.order_by(SOLD_UNITS.desc(), Product.created_at.desc()).limit(HIGHLIGHTS_PER_GROUP)).all(),
    )


@app.get("/api/products/slug/{slug}", response_model=ProductOut)
def get_product_by_slug(slug: str, db: Session = Depends(get_db)):
    """Ficha pública: un producto `inactive` no se muestra en la tienda, así que por URL tampoco."""
    item = db.scalar(select(Product).where(Product.slug == slug, Product.status.in_(PUBLIC_STATUSES)))
    if not item:
        raise HTTPException(status_code=404, detail="Producto no encontrado.")
    return item


@app.get("/api/products/{product_id}", response_model=ProductOut)
def get_product(product_id: str, db: Session = Depends(get_db)):
    item = db.scalar(select(Product).where(Product.id == product_id))
    if not item: raise HTTPException(status_code=404, detail="Producto no encontrado.")
    return item


@app.post("/api/products", response_model=ProductOut, status_code=201, dependencies=[Depends(require_admin)])
def create_product(payload: ProductIn, db: Session = Depends(get_db)):
    data = payload.model_dump()
    if data["category_id"]: find_or_404(db, Category, data["category_id"])
    return commit(db, Product(**data))


@app.put("/api/products/{product_id}", response_model=ProductOut, dependencies=[Depends(require_admin)])
def update_product(product_id: str, payload: ProductIn, db: Session = Depends(get_db)):
    product = find_or_404(db, Product, product_id)
    data = payload.model_dump()
    if data["category_id"]: find_or_404(db, Category, data["category_id"])
    for key, value in data.items(): setattr(product, key, value)
    return commit(db, product)


@app.delete("/api/products/{product_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_product(product_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, Product, product_id)); db.commit(); return Response(status_code=204)


# ── Agenda de pedidos ───────────────────────────────────────────────────────

def slot_out(slot: TimeSlot) -> TimeSlotOut:
    data = TimeSlotOut.model_validate(slot)
    data.zone_name = slot.zone.name if slot.zone else None
    return data


@app.get("/api/time-slots", response_model=list[TimeSlotOut])
def list_time_slots(zone_id: str | None = None, include_disabled: bool = False, db: Session = Depends(get_db)):
    """Franjas horarias por punto de retiro (D18). Sin `zone_id` devuelve las de todos los puntos."""
    query = select(TimeSlot).options(selectinload(TimeSlot.zone)).order_by(TimeSlot.start_time)
    if zone_id: query = query.where(TimeSlot.zone_id == zone_id)
    if not include_disabled: query = query.where(TimeSlot.enabled.is_(True))
    return [slot_out(slot) for slot in db.scalars(query).all()]


@app.post("/api/time-slots", response_model=TimeSlotOut, status_code=201, dependencies=[Depends(require_admin)])
def create_time_slot(payload: TimeSlotIn, db: Session = Depends(get_db)):
    find_or_404(db, ShippingZone, payload.zone_id)  # la franja siempre cuelga de un punto
    return slot_out(commit(db, TimeSlot(**payload.model_dump())))


@app.patch("/api/time-slots/{slot_id}", response_model=TimeSlotOut, dependencies=[Depends(require_admin)])
def update_time_slot(slot_id: str, payload: TimeSlotPatch, db: Session = Depends(get_db)):
    """Edición parcial: solo se aplican los campos enviados (los `null` se ignoran)."""
    slot = find_or_404(db, TimeSlot, slot_id)
    changes = {key: value for key, value in payload.model_dump(exclude_unset=True).items() if value is not None}
    if changes.get("zone_id"): find_or_404(db, ShippingZone, changes["zone_id"])
    for key, value in changes.items():
        setattr(slot, key, value)
    return slot_out(commit(db, slot))


@app.delete("/api/time-slots/{slot_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_time_slot(slot_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, TimeSlot, slot_id)); db.commit(); return Response(status_code=204)


@app.get("/api/closed-days", response_model=list[ClosedDayOut])
def list_closed_days(db: Session = Depends(get_db)): return db.scalars(select(ClosedDay).order_by(ClosedDay.date)).all()


@app.post("/api/closed-days", response_model=ClosedDayOut, status_code=201, dependencies=[Depends(require_admin)])
def create_closed_day(payload: ClosedDayIn, db: Session = Depends(get_db)): return commit(db, ClosedDay(**payload.model_dump()))


@app.delete("/api/closed-days/{day_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_closed_day(day_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, ClosedDay, day_id)); db.commit(); return Response(status_code=204)


@app.get("/api/shipping-zones", response_model=list[ShippingZoneOut])
def list_shipping_zones(include_inactive: bool = False, db: Session = Depends(get_db)):
    query = select(ShippingZone).order_by(ShippingZone.name)
    if not include_inactive: query = query.where(ShippingZone.active.is_(True))
    return db.scalars(query).all()


@app.post("/api/shipping-zones", response_model=ShippingZoneOut, status_code=201, dependencies=[Depends(require_admin)])
def create_shipping_zone(payload: ShippingZoneIn, db: Session = Depends(get_db)): return commit(db, ShippingZone(**payload.model_dump()))


@app.patch("/api/shipping-zones/{zone_id}", response_model=ShippingZoneOut, dependencies=[Depends(require_admin)])
def update_shipping_zone(zone_id: str, payload: ShippingZonePatch, db: Session = Depends(get_db)):
    """Edición parcial: solo se aplican los campos enviados (los `null` se ignoran, salvo
    `location`, que se puede vaciar enviándola en `null`)."""
    zone = find_or_404(db, ShippingZone, zone_id)
    changes = payload.model_dump(exclude_unset=True)
    if "location" in changes and not changes["location"]:
        zone.location = None
    for key, value in changes.items():
        if value is not None: setattr(zone, key, value)
    return commit(db, zone)


@app.delete("/api/shipping-zones/{zone_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_shipping_zone(zone_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, ShippingZone, zone_id)); db.commit(); return Response(status_code=204)


# ── Envío a domicilio (D44) ─────────────────────────────────────────────────
# Zonas de cobertura **locales** definidas por país > región > ciudad (comuna), cada una con su tarifa y
# su límite de cobro. Son un concepto aparte de los puntos de retiro: la tienda puede tener las dos cosas.
# Mientras no haya ninguna zona activa, el carrito y el checkout no mencionan el envío.

@app.get("/api/delivery-zones", response_model=list[DeliveryZoneOut])
def list_delivery_zones(include_inactive: bool = False, db: Session = Depends(get_db)):
    """Zonas de envío. La tienda solo ve las activas; el panel pide `include_inactive=true`."""
    query = select(DeliveryZone).order_by(DeliveryZone.region, DeliveryZone.city)
    if not include_inactive:
        query = query.where(DeliveryZone.active.is_(True))
    return db.scalars(query).all()


@app.post("/api/delivery-zones", response_model=DeliveryZoneOut, status_code=201, dependencies=[Depends(require_admin)])
def create_delivery_zone(payload: DeliveryZoneIn, db: Session = Depends(get_db)):
    return commit(db, DeliveryZone(**payload.model_dump()))


@app.patch("/api/delivery-zones/{zone_id}", response_model=DeliveryZoneOut, dependencies=[Depends(require_admin)])
def update_delivery_zone(zone_id: str, payload: DeliveryZonePatch, db: Session = Depends(get_db)):
    """Edición parcial: solo se aplican los campos enviados."""
    zone = find_or_404(db, DeliveryZone, zone_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(zone, key, value)
    return commit(db, zone)


@app.delete("/api/delivery-zones/{zone_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_delivery_zone(zone_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, DeliveryZone, zone_id)); db.commit(); return Response(status_code=204)


# ── Reviews / comentarios ───────────────────────────────────────────────────

@app.get("/api/reviews", response_model=list[ReviewOut])
def list_public_reviews(product_id: str | None = None, db: Session = Depends(get_db)):
    query = select(Review).options(selectinload(Review.product)).where(Review.status == "approved").order_by(Review.created_at.desc())
    if product_id: query = query.where(Review.product_id == product_id)
    return [_review_out(r) for r in db.scalars(query).all()]


@app.get("/api/reviews/admin", response_model=list[ReviewOut], dependencies=[Depends(require_admin)])
def list_pending_reviews(db: Session = Depends(get_db)):
    """Moderación (D45): el panel solo muestra los comentarios **pendientes**. Los aprobados pasan a la
    tienda y los rechazados se borran, así que ninguno de los dos vuelve a esta lista."""
    query = (
        select(Review)
        .options(selectinload(Review.product))
        .where(Review.status == "pending")
        .order_by(Review.created_at.desc())
    )
    return [_review_out(r) for r in db.scalars(query).all()]


@app.post("/api/reviews", response_model=ReviewOut, status_code=201)
def create_review(payload: ReviewIn, db: Session = Depends(get_db)):
    find_or_404(db, Product, payload.product_id)
    return commit(db, Review(**payload.model_dump(), status="pending"))


@app.patch("/api/reviews/{review_id}/status", response_model=ReviewOut, dependencies=[Depends(require_admin)])
def update_review_status(review_id: str, payload: ReviewStatusPatch, db: Session = Depends(get_db)):
    """Modera un comentario (D45). Aprobarlo lo publica en la tienda; **rechazarlo lo borra** (no queda
    pendiente de nada). El borrado devuelve los datos del comentario para que la interfaz pueda despedirlo."""
    review = find_or_404(db, Review, review_id)
    if payload.status == "rejected":
        data = _review_out(review)
        db.delete(review)
        db.commit()
        return data
    review.status = payload.status
    return commit(db, review)


@app.delete("/api/reviews/{review_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_review(review_id: str, db: Session = Depends(get_db)):
    db.delete(find_or_404(db, Review, review_id)); db.commit(); return Response(status_code=204)


def _review_out(review: Review) -> ReviewOut:
    data = ReviewOut.model_validate(review)
    data.product_name = review.product.name if review.product else None
    return data


# ── Órdenes ─────────────────────────────────────────────────────────────────

# Estados que siguen **abiertos**: pendientes de retirar o ya enviados. El panel pide solo estos en el día
# a día, que es donde está la utilidad y donde el listado nunca crece a cientos; el historial completo se
# pide con `?include_closed=true` (el filtro de la tabla lo ata a sus opciones). Los reportes no dependen
# de esta lista: agregan por su cuenta en `/api/reports`.
OPEN_ORDER_STATUSES = ("pending", "shipped")


@app.get("/api/orders", response_model=list[OrderOut], dependencies=[Depends(require_admin)])
def list_orders(include_closed: bool = False, db: Session = Depends(get_db)):
    """Pedidos del panel. Por defecto solo los **abiertos** (`pending`/`shipped`); con
    `include_closed=true` entra también el historial (`delivered`/`cancelled`/`refunded`)."""
    query = select(Order).options(selectinload(Order.items), selectinload(Order.time_slot), selectinload(Order.shipping_zone)).order_by(Order.created_at.desc())
    if not include_closed:
        query = query.where(Order.status.in_(OPEN_ORDER_STATUSES))
    return [order_out(o) for o in db.scalars(query).all()]


def resolve_delivery_fee(db: Session, payload: OrderIn, subtotal: int) -> int:
    """Tarifa de envío del pedido (D44), recalculada en la API a partir de la dirección.

    Busca la zona **activa** que cubre la comuna (país > región > ciudad) y aplica su tarifa; si el
    subtotal alcanza el **límite de cobro** de la zona, el envío es gratis. Nunca se confía en el monto
    que mande el cliente: el `total` se rearma acá. Si no hay zona que cubra la dirección, se rechaza el
    pedido en vez de cobrar un envío inventado.
    """
    if payload.delivery_method != "delivery":
        return 0
    region = (payload.shipping_region or "").strip()
    city = (payload.shipping_city or "").strip()
    address = (payload.shipping_address or "").strip()
    if not address or not region or not city:
        raise HTTPException(status_code=422, detail="Completa la dirección de envío: calle, región y comuna.")
    # El país también filtra: sin él, dos zonas con la misma región y comuna (o una fila vieja sin país)
    # podían devolver más de una y `db.scalar` levantaba `MultipleResultsFound` → 500. `.first()` toma la
    # más antigua si quedaran duplicados, en vez de reventar el checkout.
    zone = db.scalars(
        select(DeliveryZone)
        .where(
            func.lower(DeliveryZone.country) == DELIVERY_COUNTRY.lower(),
            func.lower(DeliveryZone.region) == region.lower(),
            func.lower(DeliveryZone.city) == city.lower(),
            DeliveryZone.active.is_(True),
        )
        .order_by(DeliveryZone.created_at)
        .limit(1)
    ).first()
    if not zone:
        raise HTTPException(status_code=409, detail="No tenemos envío a esa comuna. Revisa la dirección o escríbenos por WhatsApp.")
    if zone.free_threshold and subtotal >= zone.free_threshold:
        return 0
    return zone.fee


def validate_products(db: Session, items) -> None:
    """Valida que los productos del pedido existan, en **una** consulta (antes era un `db.get` por ítem).

    La tienda es «bajo pedido» (D35): el stock no bloquea la compra, solo se valida que el producto
    exista, porque el catálogo pudo cambiar entre que el cliente armó el carrito y confirmó. Se llama en
    el alta y en la edición del pedido, antes de tocar la orden (así un ítem inválido no deja nada a
    medio escribir).
    """
    product_ids = {item.product_id for item in items if item.product_id}
    if not product_ids:
        return
    existing = set(db.scalars(select(Product.id).where(Product.id.in_(product_ids))).all())
    for item in items:
        if item.product_id and item.product_id not in existing:
            raise HTTPException(status_code=409, detail=f"Producto «{item.name}» no encontrado.")


def validate_schedule(db: Session, payload: OrderIn) -> None:
    """Verifica que la franja exista, esté habilitada, sea del punto elegido y aplique a ese día.

    Un pedido de **envío** (D44) no usa punto ni franja: su dirección y su tarifa se resuelven aparte
    (`resolve_delivery_fee`). Las **fechas cerradas** puntuales son una regla de disponibilidad de la
    tienda: el checkout no ofrece esos días, pero el admin puede registrar un pedido fuera de agenda
    (p. ej. una excepción acordada).
    """
    if payload.delivery_method == "delivery" or not payload.time_slot_id:
        return
    slot = db.get(TimeSlot, payload.time_slot_id)
    if not slot:
        raise HTTPException(status_code=409, detail="La franja horaria elegida no existe.")
    if not slot.enabled:
        raise HTTPException(status_code=409, detail="La franja horaria elegida no está disponible.")
    if payload.shipping_zone_id and slot.zone_id != payload.shipping_zone_id:
        raise HTTPException(status_code=409, detail="La franja horaria no pertenece al punto de retiro elegido.")
    if payload.scheduled_date:
        weekday = (payload.scheduled_date.weekday() + 1) % 7  # 0 domingo … 6 sábado
        if weekday not in (slot.weekdays or []):
            raise HTTPException(status_code=409, detail="La franja horaria no está disponible ese día de la semana.")


@app.post("/api/orders", response_model=OrderOut, status_code=201)
def create_order(payload: OrderIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    validate_schedule(db, payload)
    validate_products(db, payload.items)
    subtotal = sum(item.unit_price * item.quantity for item in payload.items)
    # La tarifa de envío se recalcula en el servidor (D44): el `total` es subtotal + envío.
    shipping_fee = resolve_delivery_fee(db, payload, subtotal)
    total = subtotal + shipping_fee
    customer_profile = None
    if payload.customer_email:
        customer_profile = db.scalar(select(Profile).where(Profile.email == payload.customer_email.strip().lower()))
    order = Order(**payload.model_dump(exclude={"items", "customer_id"}), total=total, shipping_fee=shipping_fee)
    if customer_profile:
        order.customer_id = customer_profile.id
    elif payload.customer_id:
        if db.get(Profile, payload.customer_id) is None:
            db.rollback()
            raise HTTPException(status_code=409, detail="Cliente no encontrado.")
        order.customer_id = payload.customer_id
    db.add(order)
    db.flush()
    for item in payload.items:
        db.add(OrderItem(order_id=order.id, **item.model_dump()))
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="No se pudo registrar el pedido.") from error
    order = db.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.time_slot), selectinload(Order.shipping_zone)).where(Order.id == order.id))
    out = order_out(order)
    # El correo (cliente + tienda) sale **después** de responder: la request ya no espera a Resend.
    store = db.get(StoreSettings, True)
    background.add_task(
        notify_order_created,
        order_notification(order, out, (store.contact_email if store else None) or ""),
    )
    return out


@app.patch("/api/orders/{order_id}/status", response_model=OrderOut, dependencies=[Depends(require_admin)])
def update_order_status(order_id: str, payload: OrderStatusPatch, db: Session = Depends(get_db)):
    """Cambia el estado del pedido. No toca el stock: la tienda trabaja **bajo pedido** (D35)."""
    order = find_or_404(db, Order, order_id)
    order.status = payload.status
    db.commit()
    # Se relee con sus relaciones y se devuelve por `order_out`, igual que el resto de los endpoints: así
    # la respuesta trae la franja y el punto de retiro resueltos (antes volvían en `null` porque se
    # devolvía la entidad de SQLAlchemy tal cual).
    updated = db.scalar(
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.time_slot), selectinload(Order.shipping_zone))
        .where(Order.id == order_id)
    )
    return order_out(updated)


@app.put("/api/orders/{order_id}", response_model=OrderOut, dependencies=[Depends(require_admin)])
def update_order(order_id: str, payload: OrderIn, db: Session = Depends(get_db)):
    """Corrige los datos de un pedido. No toca el stock ni el estado (el estado se cambia en su endpoint).

    Valida la agenda y los productos igual que el alta: al editar se puede cambiar la fecha, la franja o
    los ítems, y antes el PUT guardaba una combinación fecha/franja imposible (o un producto inexistente).
    """
    order = find_or_404(db, Order, order_id)
    validate_schedule(db, payload)
    validate_products(db, payload.items)
    subtotal = sum(item.unit_price * item.quantity for item in payload.items)
    shipping_fee = resolve_delivery_fee(db, payload, subtotal)
    for key, value in payload.model_dump(exclude={"items", "customer_id", "status"}).items():
        setattr(order, key, value)
    order.shipping_fee = shipping_fee
    order.total = subtotal + shipping_fee
    order.items = [OrderItem(**item.model_dump()) for item in payload.items]
    db.commit()
    order = db.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.time_slot), selectinload(Order.shipping_zone)).where(Order.id == order_id))
    return order_out(order)


@app.get("/api/orders/me")
def my_orders(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    session = verify_session_token(bearer_token(authorization))
    if not session:
        raise HTTPException(status_code=401, detail="Sesión no válida o expirada.")
    rows = db.scalars(
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.time_slot), selectinload(Order.shipping_zone))
        .where(Order.customer_id == session.get("sub"))
        .order_by(Order.created_at.desc())
    ).all()
    return [order_out(o) for o in rows]


# ── Reportes del negocio (D21) ──────────────────────────────────────────────


def report_window(start: date | None, end: date | None) -> list:
    """Filtros de fecha del tramo `[start 00:00, end 00:00)` en UTC; sin fechas, todo el historial."""
    filters = []
    if start is not None:
        filters.append(Order.created_at >= datetime.combine(start, time.min, tzinfo=timezone.utc))
    if end is not None:
        filters.append(Order.created_at < datetime.combine(end, time.min, tzinfo=timezone.utc))
    return filters


def report_totals(db: Session, start: date | None, end: date | None) -> ReportTotalsOut:
    """Totales de un tramo, agregados en **SQL**.

    Los cancelados y reembolsados cuentan como pedido, pero no como venta (y por eso no suman unidades
    ni ingresos). Antes la API bajaba todos los pedidos con sus ítems y sumaba en Python: el costo
    crecía con el historial y la memoria del proceso. Ahora son dos consultas de agregación, sin traer
    una sola fila de pedido.
    """
    filters = report_window(start, end)
    sales_only = Order.status.notin_(REPORT_NOT_SALES)
    orders, sales_orders, revenue = db.execute(
        select(
            func.count(Order.id),
            func.coalesce(func.sum(case((sales_only, 1), else_=0)), 0),
            func.coalesce(func.sum(case((sales_only, Order.total), else_=0)), 0),
        ).where(*filters)
    ).one()
    units = db.scalar(
        select(func.coalesce(func.sum(OrderItem.quantity), 0))
        .select_from(OrderItem)
        .join(Order, OrderItem.order_id == Order.id)
        .where(*filters, sales_only)
    )
    return ReportTotalsOut(
        orders=int(orders or 0),
        sales_orders=int(sales_orders or 0),
        units=int(units or 0),
        revenue=int(revenue or 0),
    )


@app.get("/api/reports", response_model=ReportOut, dependencies=[Depends(require_admin)])
def store_reports(
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    compare: bool = False,
    db: Session = Depends(get_db),
):
    """Reportes del negocio (D21) calculados en la API.

    El panel bajaba **todos** los pedidos con sus ítems y sumaba en el navegador; ahora pide este
    endpoint por período y recibe los números ya agregados, así que el peso de la respuesta no crece con
    el historial. `to` es **exclusivo** (el día siguiente) y las fechas se interpretan en UTC, como la
    fecha de creación de los pedidos; sin fechas se reporta todo el historial.
    """
    filters = report_window(start, end)
    sales_only = Order.status.notin_(REPORT_NOT_SALES)

    # Productos vendidos en el período. Se agrupa por **nombre**, que es lo que muestra el panel; la
    # categoría la resuelve el frontend con su catálogo, igual que antes.
    product_rows = db.execute(
        select(
            OrderItem.name,
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.unit_price * OrderItem.quantity),
        )
        .join(Order, OrderItem.order_id == Order.id)
        .where(*filters, sales_only)
        .group_by(OrderItem.name)
        .order_by(func.sum(OrderItem.quantity).desc(), func.sum(OrderItem.unit_price * OrderItem.quantity).desc())
    ).all()

    # Dónde retiran los pedidos: el punto de retiro (todos son presenciales, D33). Las unidades salen de
    # una subconsulta por pedido, así el `GROUP BY` del punto no multiplica filas al unir los ítems.
    units_by_order = (
        select(OrderItem.order_id.label("order_id"), func.sum(OrderItem.quantity).label("units"))
        .group_by(OrderItem.order_id)
        .subquery()
    )
    place_label = func.coalesce(ShippingZone.name, Order.location, "Sin punto definido").label("label")
    place_rows = db.execute(
        select(
            place_label,
            func.count(Order.id),
            func.coalesce(func.sum(units_by_order.c.units), 0),
            func.coalesce(func.sum(Order.total), 0),
        )
        .select_from(Order)
        .outerjoin(ShippingZone, Order.shipping_zone_id == ShippingZone.id)
        .outerjoin(units_by_order, units_by_order.c.order_id == Order.id)
        .where(*filters, sales_only)
        .group_by(place_label)
        .order_by(func.sum(Order.total).desc())
    ).all()

    # Franja de retiro agendada: sirve para planificar producción y horarios.
    slot_rows = db.execute(
        select(TimeSlot.start_time, TimeSlot.end_time, func.count(Order.id))
        .select_from(Order)
        .join(TimeSlot, Order.time_slot_id == TimeSlot.id)
        .where(*filters, sales_only)
        .group_by(TimeSlot.start_time, TimeSlot.end_time)
    ).all()

    # Día de la semana agendado: se cuenta en Python sobre la columna de fechas (una sola consulta
    # estrecha) porque `extract('dow')` no se compila igual en PostgreSQL y en SQLite, que es con lo que
    # corre la suite.
    weekdays: dict[int, int] = {}
    for scheduled in db.scalars(select(Order.scheduled_date).where(*filters, sales_only, Order.scheduled_date.isnot(None))).all():
        weekday = (scheduled.weekday() + 1) % 7  # 0 domingo … 6 sábado
        weekdays[weekday] = weekdays.get(weekday, 0) + 1

    # Comparación con el tramo anterior de igual largo (solo si lo piden y hay fechas).
    previous = None
    if compare and start is not None and end is not None:
        length = end - start
        previous = report_totals(db, start - length, start)

    # Pedidos del período que todavía no se retiran, y el pedido más antiguo (el selector de meses del
    # panel usa esa fecha).
    pending_pickup = db.scalar(select(func.count(Order.id)).where(*filters, Order.status.in_(OPEN_ORDER_STATUSES)))
    oldest = db.scalar(select(Order.created_at).order_by(Order.created_at.asc()).limit(1))

    return ReportOut(
        from_date=start,
        to_date=end,
        **report_totals(db, start, end).model_dump(),
        pending_pickup=int(pending_pickup or 0),
        oldest_order_at=oldest,
        previous=previous,
        products=[
            ReportProductOut(name=name, units=int(units), revenue=int(revenue))
            for name, units, revenue in product_rows
        ],
        places=[
            ReportPlaceOut(label=label, orders=int(orders), units=int(units), revenue=int(revenue))
            for label, orders, units, revenue in place_rows
        ],
        weekdays=[ReportWeekdayOut(weekday=day, orders=count) for day, count in sorted(weekdays.items(), key=lambda row: -row[1])],
        slots=[
            ReportSlotOut(label=f"{start_time}–{end_time}", orders=int(orders))
            for start_time, end_time, orders in sorted(slot_rows, key=lambda row: -row[2])
        ],
    )


# ── Imágenes ────────────────────────────────────────────────────────────────

@app.post("/api/upload", dependencies=[Depends(require_admin)])
async def upload_image(file: UploadFile = File(...)):
    """Guarda una imagen del panel y devuelve su URL.

    Se valida la **extensión** (no se sube cualquier archivo con nombre de imagen: la carpeta se sirve
    tal cual) y el **tamaño** (se lee con tope, así un archivo enorme no se carga entero en memoria).
    """
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Formato no permitido. Sube una imagen PNG, JPG, WEBP, GIF o AVIF.",
        )
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="La imagen supera los 5 MB.")
    if not data:
        raise HTTPException(status_code=400, detail="El archivo está vacío.")
    name = f"{uuid.uuid4()}{ext}"
    with open(os.path.join(UPLOAD_DIR, name), "wb") as handle:
        handle.write(data)
    return {"url": f"/uploads/{name}"}


# ── Feed de Instagram propio (D30) ──────────────────────────────────────────

INSTAGRAM_DEFAULT_LIMIT = 15
INSTAGRAM_MAX_LIMIT = 50


@app.get("/api/instagram/feed", response_model=InstagramFeedOut)
def instagram_feed(limit: int = INSTAGRAM_DEFAULT_LIMIT, db: Session = Depends(get_db)):
    """Últimas publicaciones ya normalizadas para el widget de la tienda (`lib/instagram.ts`).

    Es público (lo consume la tienda) y **nunca devuelve el token**: el token vive en este proceso y la
    respuesta solo trae imagen, enlace, descripción, likes y comentarios. Sin credenciales la sección no
    se dibuja y la respuesta es `configured: false`, que no es un error.
    """
    limit = max(1, min(limit, INSTAGRAM_MAX_LIMIT))
    if not instagram.feed_configured(db):
        return InstagramFeedOut(configured=False, posts=[])
    try:
        posts = instagram.fetch_posts(db, limit)
    except instagram.InstagramError as error:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"No se pudo leer el feed de Instagram: {error}") from error
    return InstagramFeedOut(configured=True, posts=posts)


def instagram_status(db: Session) -> InstagramTokenStatusOut:
    """Estado del token para diagnosticar la renovación automática (el token en sí no sale de acá)."""
    row = instagram.stored_token(db)
    token, source = instagram.current_token(db)
    account = instagram.account_user_id(db)
    refreshed = instagram.as_utc(row.refreshed_at)
    return InstagramTokenStatusOut(
        configured=bool(token) and bool(account),
        user_id=account or None,
        source=source if token else None,
        refreshed_at=refreshed,
        next_refresh_at=refreshed + timedelta(days=settings.instagram_refresh_days) if refreshed else None,
        last_error=row.last_error,
    )


@app.get("/api/instagram/token", response_model=InstagramTokenStatusOut, dependencies=[Depends(require_admin)])
def instagram_token_status(db: Session = Depends(get_db)):
    """Cuándo se renovó el token y cuándo tocará, más el motivo del último fallo (solo admin)."""
    return instagram_status(db)


@app.put("/api/instagram/token", response_model=InstagramTokenStatusOut, dependencies=[Depends(require_admin)])
def instagram_token_save(payload: InstagramTokenIn, db: Session = Depends(get_db)):
    """Carga el token y la cuenta del feed (lo usa la siembra de la demo).

    Valida el token pidiendo la última publicación de la cuenta antes de guardarlo: un valor vencido se
    rechaza con su motivo en vez de dejar la sección vacía. Si no se pasa `user_id` se usa el que devuelve
    Instagram (`GET /me`). La respuesta es el mismo estado que el `GET` y **nunca** incluye el token.
    """
    try:
        instagram.save_credentials(db, payload.access_token, payload.user_id)
    except instagram.InstagramError as error:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Instagram rechazó el token: {error}") from error
    return instagram_status(db)


@app.post("/api/instagram/refresh", response_model=InstagramTokenStatusOut, dependencies=[Depends(require_admin)])
def instagram_refresh(db: Session = Depends(get_db)):
    """Fuerza la renovación: el mismo trabajo que hace la tarea de fondo, para probarlo o adelantarlo."""
    try:
        instagram.refresh_token(db)
    except instagram.InstagramError as error:
        # Mismo comportamiento que la tarea de fondo: el motivo queda guardado para poder mostrarlo.
        row = instagram.stored_token(db)
        row.last_error = str(error)
        db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"No se pudo renovar el token de Instagram: {error}") from error
    return instagram_status(db)


# ── Contenido y ajustes ─────────────────────────────────────────────────────

def store_settings(db: Session) -> StoreSettings:
    """Fila única de ajustes, creada con sus valores por defecto si la instalación es nueva.

    El GET la crea porque la tabla no tiene fila hasta el primer guardado (sin ella la respuesta no
    tendría `name` ni `updated_at`). Si dos peticiones la crean a la vez, la segunda choca con la PK: en
    vez de devolver un 409 en un GET, se relee la fila que ganó.
    """
    record = db.get(StoreSettings, True)
    if record is not None:
        return record
    record = StoreSettings(id=True)
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        current = db.get(StoreSettings, True)
        if current is None:
            raise
        return current
    db.refresh(record)
    return record


@app.get("/api/settings", response_model=SettingsOut)
def get_store_settings(db: Session = Depends(get_db)):
    return store_settings(db)


@app.put("/api/settings", response_model=SettingsOut, dependencies=[Depends(require_admin)])
def update_store_settings(payload: SettingsIn, db: Session = Depends(get_db)):
    record = store_settings(db)
    for key, value in payload.model_dump().items(): setattr(record, key, value)
    return commit(db, record)