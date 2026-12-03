import csv
import datetime as dt
import io
import os
import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import services as svc
from .db import get_db
from .models import (AuditLog, Booking, BookingStatus, Customer, Restaurant, RestaurantTable,
                     Role, Shift, ShiftRule, User, WaitlistEntry, Zone, utcnow)
from .schemas import (AuditOut, AvailabilitySlot, BookingOut, CustomerOut, LoginIn, PublicBookingIn,
                      RegisterIn, ShiftIn, ShiftOut, StaffBookingIn, TableIn, TableOut, TableUpdate,
                      TerraceIn, WaitlistIn, WaitlistOut)
from .security import create_token, current_user, hash_password, require, verify_password
from .services import DomainError

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])
public_router = APIRouter(prefix="/api/public/{slug}", tags=["public"])
staff_router = APIRouter(prefix="/api/staff", tags=["staff"], dependencies=[Depends(current_user)])

# Hash de referencia: si el correo no existe, se comprueba igualmente una contraseña
# para que la respuesta tarde lo mismo y no se pueda saber qué cuentas existen
_DUMMY_HASH = hash_password("contraseña-inventada-para-igualar-tiempos")

REGISTER_MAX_PER_HOUR = int(os.getenv("REGISTER_MAX_PER_HOUR", "5"))
_register_hits: dict[str, list[float]] = defaultdict(list)


def _check_register_rate(ip: str) -> None:
    # Límite por IP guardado en memoria del proceso. Sirve para un solo servidor;
    # con varios procesos o detrás de un proxy hay que usar Redis o el límite del proxy.
    now = time.monotonic()
    hits = [t for t in _register_hits[ip] if now - t < 3600]
    if len(hits) >= REGISTER_MAX_PER_HOUR:
        _register_hits[ip] = hits
        raise HTTPException(429, "Demasiados registros desde esta conexión. Prueba más tarde.")
    hits.append(now)
    _register_hits[ip] = hits


def _restaurant(db: Session, slug: str) -> Restaurant:
    r = db.scalar(select(Restaurant).where(Restaurant.slug == slug))
    if r is None:
        raise HTTPException(404, "Restaurante no encontrado")
    return r


def _own(db: Session, model, user: User, obj_id: int):
    # 404 también si el registro es de otro restaurante: no se revela que exista
    obj = db.get(model, obj_id)
    if obj is None or obj.restaurant_id != user.restaurant_id:
        raise HTTPException(404, "No encontrado")
    return obj


def _safe(value: str) -> str:
    # Evita inyección de fórmulas al abrir el CSV en Excel
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


# ---------- Autenticación y alta de restaurantes ----------

@auth_router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    # TODO antes de producción: límite de intentos por IP
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        raise HTTPException(401, "Credenciales no válidas")
    if not user.active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Credenciales no válidas")
    return {"access_token": create_token(user), "token_type": "bearer"}


@auth_router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    _check_register_rate(request.client.host if request.client else "desconocida")
    if db.scalar(select(User.id).where(User.email == body.email)) is not None:
        raise HTTPException(409, "Ya existe una cuenta con ese correo")
    r = Restaurant(slug=svc.unique_slug(db, body.restaurant_name), name=body.restaurant_name,
                   timezone=body.timezone, covers_per_shift=46, guarantee_from=6, no_show_fee_eur=15)
    db.add(r)
    db.flush()
    user = User(restaurant_id=r.id, email=body.email, password_hash=hash_password(body.password),
                role=Role.admin)
    db.add(user)
    db.flush()
    svc.log(db, r.id, user.id, "account.register", "restaurant", r.id)
    try:
        db.commit()
    except IntegrityError:            # dos registros simultáneos con el mismo correo
        db.rollback()
        raise HTTPException(409, "Ya existe una cuenta con ese correo")
    return {"access_token": create_token(user), "token_type": "bearer", "restaurant_slug": r.slug}


# ---------- Público: widget de reservas ----------

@public_router.get("/info")
def public_info(slug: str, db: Session = Depends(get_db)):
    r = _restaurant(db, slug)
    return {"name": r.name, "guarantee_from": r.guarantee_from, "no_show_fee_eur": r.no_show_fee_eur}


@public_router.get("/availability", response_model=list[AvailabilitySlot])
def availability(slug: str, date: dt.date, guests: int = Query(ge=1, le=8),
                 zone: Zone | None = None, db: Session = Depends(get_db)):
    r = _restaurant(db, slug)
    return [AvailabilitySlot(time=t, shift=s, available=ok)
            for t, s, ok in svc.availability(db, r, date, guests, zone)]


@public_router.post("/bookings", response_model=BookingOut, status_code=201)
def public_booking(slug: str, body: PublicBookingIn, db: Session = Depends(get_db)):
    # TODO antes de producción: límite de peticiones por IP y verificación anti-bot (Turnstile)
    r = _restaurant(db, slug)
    b = svc.create_booking(
        db, r.id, day=body.date, time=body.time, guests=body.guests, name=body.name,
        phone=body.phone, allergens=body.allergens, notes=body.notes, source="Web directa",
        zone=body.zone, consent_at=utcnow(),
    )
    db.commit()
    db.refresh(b)
    return b


# ---------- Personal: cuenta ----------

@staff_router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Restaurant, user.restaurant_id)
    return {"email": user.email, "role": user.role.value, "restaurant": r.name, "slug": r.slug}


# ---------- Personal: sala ----------

@staff_router.get("/bookings", response_model=list[BookingOut])
def list_bookings(date: dt.date, shift: Shift, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    q = select(Booking).where(
        Booking.restaurant_id == user.restaurant_id,
        Booking.date == date,
        Booking.shift == shift,
        Booking.status != BookingStatus.cancelled,
    ).order_by(Booking.starts_at)
    return db.scalars(q).all()


@staff_router.post("/bookings", response_model=BookingOut, status_code=201)
def create_staff_booking(body: StaffBookingIn, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    b = svc.create_booking(
        db, user.restaurant_id, day=body.date, time=body.time, guests=body.guests,
        name=body.name, phone=body.phone, allergens=body.allergens, notes=body.notes,
        source="Walk-in" if body.walkin else "Sala", table_id=body.table_id, walkin=body.walkin,
    )
    db.flush()
    svc.log(db, user.restaurant_id, user.id, "booking.create", "booking", b.id)
    db.commit()
    db.refresh(b)
    return b


@staff_router.post("/bookings/{booking_id}/{action}", response_model=BookingOut)
def booking_action(booking_id: int, action: str, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    fn = svc.ACTIONS.get(action)
    if fn is None:
        raise HTTPException(404, "Acción no existe")
    b = _own(db, Booking, user, booking_id)
    fn(b)                            # lanza DomainError (409) si la transición no es válida
    svc.log(db, user.restaurant_id, user.id, f"booking.{action}", "booking", b.id)
    db.commit()
    db.refresh(b)
    return b


@staff_router.get("/restaurant")
def get_restaurant(user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Restaurant, user.restaurant_id)
    return {"name": r.name, "terrace_open": r.terrace_open, "covers_per_shift": r.covers_per_shift,
            "guarantee_from": r.guarantee_from, "no_show_fee_eur": r.no_show_fee_eur}


@staff_router.put("/restaurant/terrace")
def set_terrace(body: TerraceIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Restaurant, user.restaurant_id)
    r.terrace_open = body.terrace_open
    svc.log(db, user.restaurant_id, user.id, "terrace.set", "restaurant", r.id)
    db.commit()
    return {"terrace_open": r.terrace_open}


# ---------- Configuración: mesas (lectura para todo el personal, cambios solo admin) ----------

@staff_router.get("/tables", response_model=list[TableOut])
def list_tables(include_inactive: bool = False, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    q = select(RestaurantTable).where(RestaurantTable.restaurant_id == user.restaurant_id)
    if not include_inactive:
        q = q.where(RestaurantTable.active.is_(True))
    return db.scalars(q.order_by(RestaurantTable.id)).all()


@staff_router.post("/tables", response_model=TableOut, status_code=201)
def create_table(body: TableIn, user: User = Depends(require(Role.admin)), db: Session = Depends(get_db)):
    svc.ensure_table_name_free(db, user.restaurant_id, body.name)
    t = RestaurantTable(restaurant_id=user.restaurant_id, name=body.name, zone=body.zone,
                        capacity=body.capacity, active=True)
    db.add(t)
    db.flush()
    svc.log(db, user.restaurant_id, user.id, "table.create", "table", t.id)
    db.commit()
    db.refresh(t)
    return t


@staff_router.put("/tables/{table_id}", response_model=TableOut)
def update_table(table_id: int, body: TableUpdate, user: User = Depends(require(Role.admin)),
                 db: Session = Depends(get_db)):
    t = _own(db, RestaurantTable, user, table_id)
    r = db.get(Restaurant, user.restaurant_id)
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}

    if "name" in changes and changes["name"] != t.name:
        svc.ensure_table_name_free(db, user.restaurant_id, changes["name"], exclude_id=t.id)
    if changes.get("active") is False and t.active and svc.future_bookings(db, r, t.id):
        raise DomainError("La mesa tiene reservas activas a partir de hoy. Muévelas antes de desactivarla.")
    if "capacity" in changes and changes["capacity"] < t.capacity and \
            svc.future_bookings(db, r, t.id, more_than=changes["capacity"]):
        raise DomainError("Hay reservas futuras con más personas que la nueva capacidad de la mesa.")

    for field, value in changes.items():
        setattr(t, field, value)
    svc.log(db, user.restaurant_id, user.id, "table.update", "table", t.id)
    db.commit()
    db.refresh(t)
    return t


# ---------- Configuración: turnos (lectura para todo el personal, cambios solo admin) ----------

@staff_router.get("/shifts", response_model=list[ShiftOut])
def list_shifts(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return list(svc.load_rules(db, user.restaurant_id).values())


@staff_router.put("/shifts/{shift}", response_model=ShiftOut)
def update_shift(shift: Shift, body: ShiftIn, user: User = Depends(require(Role.admin)),
                 db: Session = Depends(get_db)):
    r = db.get(Restaurant, user.restaurant_id)
    rule = svc.Rule(shift, body.first_slot, body.last_slot, body.slot_minutes, body.active)
    svc.check_rule(db, r.id, rule)
    if svc.conflicting_bookings(db, r, rule):
        raise DomainError("Hay reservas activas que quedarían fuera de este turno. "
                          "Muévelas o cancélalas antes de cambiarlo.")

    row = db.scalar(select(ShiftRule).where(ShiftRule.restaurant_id == r.id, ShiftRule.shift == shift))
    if row is None:
        row = ShiftRule(restaurant_id=r.id, shift=shift)
        db.add(row)
    row.first_slot, row.last_slot = rule.first_slot, rule.last_slot
    row.slot_minutes, row.active = rule.slot_minutes, rule.active
    db.flush()
    svc.log(db, r.id, user.id, "shifts.update", "shift", row.id)
    db.commit()
    return rule


# ---------- Personal: lista de espera ----------

@staff_router.get("/waitlist", response_model=list[WaitlistOut])
def list_waitlist(date: dt.date, shift: Shift, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    q = select(WaitlistEntry).where(
        WaitlistEntry.restaurant_id == user.restaurant_id,
        WaitlistEntry.date == date,
        WaitlistEntry.shift == shift,
    ).order_by(WaitlistEntry.created_at)
    return db.scalars(q).all()


@staff_router.post("/waitlist", response_model=WaitlistOut, status_code=201)
def add_waitlist(body: WaitlistIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = WaitlistEntry(restaurant_id=user.restaurant_id, date=body.date, shift=body.shift,
                      guest_name=body.name, guest_phone=body.phone, guests=body.guests)
    db.add(e)
    db.commit()
    db.refresh(e)
    return e


@staff_router.post("/waitlist/{entry_id}/notify", response_model=WaitlistOut)
def notify_waitlist(entry_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _own(db, WaitlistEntry, user, entry_id)
    e.notified_at = utcnow()
    # TODO: en lugar de enviar aquí, encolar el mensaje (tabla outbox) y que un worker lo envíe por WhatsApp
    db.commit()
    db.refresh(e)
    return e


@staff_router.delete("/waitlist/{entry_id}", status_code=204)
def delete_waitlist(entry_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _own(db, WaitlistEntry, user, entry_id)
    db.delete(e)
    db.commit()
    return Response(status_code=204)


# ---------- Clientes (datos personales y de salud) ----------

@staff_router.get("/customers", response_model=list[CustomerOut])
def list_customers(user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Customer).where(Customer.restaurant_id == user.restaurant_id).order_by(Customer.name)
    return db.scalars(q).all()


@staff_router.get("/customers/export.csv")
def export_customers(user: User = Depends(require(Role.admin)), db: Session = Depends(get_db)):
    rows = db.scalars(select(Customer).where(Customer.restaurant_id == user.restaurant_id)).all()
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")          # separador de Excel en configuración española
    writer.writerow(["Nombre", "Teléfono", "Visitas", "No presentaciones", "Alérgenos", "Notas", "Canal"])
    for c in rows:
        writer.writerow([_safe(c.name), c.phone, c.visits, c.no_shows,
                         _safe(" | ".join(c.allergens)), _safe(c.notes), _safe(c.source)])
    svc.log(db, user.restaurant_id, user.id, "customers.export", "customer", None)
    db.commit()
    return Response(
        "\ufeff" + buf.getvalue(),                     # BOM para que Excel lea bien las tildes
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="clientes_rgpd.csv"'},
    )


# ---------- Administración ----------

@staff_router.get("/audit", response_model=list[AuditOut])
def list_audit(limit: int = Query(100, ge=1, le=500), user: User = Depends(require(Role.admin)),
               db: Session = Depends(get_db)):
    q = select(AuditLog).where(AuditLog.restaurant_id == user.restaurant_id) \
        .order_by(AuditLog.id.desc()).limit(limit)
    return db.scalars(q).all()
