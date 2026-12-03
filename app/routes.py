import csv
import datetime as dt
import io

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services as svc
from .db import get_db
from .models import (AuditLog, Booking, BookingStatus, Customer, Restaurant, RestaurantTable,
                     Role, Shift, User, WaitlistEntry, Zone, utcnow)
from .schemas import (AuditOut, AvailabilitySlot, BookingOut, CustomerOut, LoginIn, PublicBookingIn,
                      StaffBookingIn, TableOut, TerraceIn, WaitlistIn, WaitlistOut)
from .security import create_token, current_user, require, verify_password

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])
public_router = APIRouter(prefix="/api/public/{slug}", tags=["public"])
staff_router = APIRouter(prefix="/api/staff", tags=["staff"], dependencies=[Depends(current_user)])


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


# ---------- Autenticación ----------

@auth_router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    # TODO antes de producción: límite de intentos por IP
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not user.active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Credenciales no válidas")
    return {"access_token": create_token(user), "token_type": "bearer"}


# ---------- Público: widget de reservas ----------

@public_router.get("/availability", response_model=list[AvailabilitySlot])
def availability(slug: str, date: dt.date, guests: int = Query(ge=1, le=8),
                 zone: Zone | None = None, db: Session = Depends(get_db)):
    r = _restaurant(db, slug)
    return [AvailabilitySlot(time=t, shift=s, available=ok)
            for t, s, ok in svc.availability(db, r, date, guests, zone)]


@public_router.post("/bookings", response_model=BookingOut, status_code=201)
def public_booking(slug: str, body: PublicBookingIn, db: Session = Depends(get_db)):
    # TODO antes de producción: límite de peticiones por IP (slowapi) y verificación anti-bot (Turnstile)
    r = _restaurant(db, slug)
    b = svc.create_booking(
        db, r.id, day=body.date, time=body.time, guests=body.guests, name=body.name,
        phone=body.phone, allergens=body.allergens, notes=body.notes, source="Web directa",
        zone=body.zone, consent_at=utcnow(),
    )
    db.commit()
    db.refresh(b)
    return b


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


@staff_router.get("/tables", response_model=list[TableOut])
def list_tables(user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(RestaurantTable).where(
        RestaurantTable.restaurant_id == user.restaurant_id,
        RestaurantTable.active.is_(True),
    ).order_by(RestaurantTable.id)
    return db.scalars(q).all()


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
def list_audit(limit: int = Query(100, le=500), user: User = Depends(require(Role.admin)),
               db: Session = Depends(get_db)):
    q = select(AuditLog).where(AuditLog.restaurant_id == user.restaurant_id) \
        .order_by(AuditLog.id.desc()).limit(limit)
    return db.scalars(q).all()
