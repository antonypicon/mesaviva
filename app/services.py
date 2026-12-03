import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import AuditLog, Booking, BookingStatus as S, Customer, Restaurant, RestaurantTable, Shift, Zone

ACTIVE = (S.pending, S.confirmed, S.seated)          # estados que ocupan mesa y aforo
PHASES = ["Entrantes", "Principales", "Postre / Cuenta"]
DURATION_MIN = 90                                    # duración media de una mesa
SHIFT_RANGES = {
    Shift.comida: (dt.time(13, 30), dt.time(16, 0)),
    Shift.cena: (dt.time(20, 30), dt.time(23, 30)),
}
SLOT_TIMES = [dt.time(13, 30), dt.time(14, 0), dt.time(14, 30), dt.time(15, 0), dt.time(15, 30),
              dt.time(20, 30), dt.time(21, 0), dt.time(21, 30), dt.time(22, 0), dt.time(22, 30)]

# Única fuente de verdad de las transiciones de estado
ALLOWED = {
    S.pending: {S.confirmed, S.seated, S.cancelled, S.no_show},
    S.confirmed: {S.seated, S.cancelled, S.no_show},
    S.seated: {S.finished},
}


class DomainError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def shift_of(t: dt.time) -> Shift | None:
    for shift, (start, end) in SHIFT_RANGES.items():
        if start <= t <= end:
            return shift
    return None


def local_today(r: Restaurant) -> dt.date:
    return dt.datetime.now(ZoneInfo(r.timezone)).date()


def _minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def busy_table_ids(db: Session, restaurant_id: int, day: dt.date, shift: Shift, time: dt.time) -> set[int]:
    q = select(Booking.table_id, Booking.starts_at).where(
        Booking.restaurant_id == restaurant_id,
        Booking.date == day,
        Booking.shift == shift,
        Booking.status.in_(ACTIVE),
    )
    return {tid for tid, starts in db.execute(q)
            if abs(_minutes(starts) - _minutes(time)) < DURATION_MIN}


def free_tables(db: Session, r: Restaurant, day: dt.date, shift: Shift, time: dt.time,
                guests: int, zone: Zone | None = None) -> list[RestaurantTable]:
    q = select(RestaurantTable).where(
        RestaurantTable.restaurant_id == r.id,
        RestaurantTable.active.is_(True),
        RestaurantTable.capacity >= guests,
    )
    if zone is not None:
        q = q.where(RestaurantTable.zone == zone)
    if not r.terrace_open:
        q = q.where(RestaurantTable.zone != Zone.terraza)
    busy = busy_table_ids(db, r.id, day, shift, time)
    tables = [t for t in db.scalars(q) if t.id not in busy]
    return sorted(tables, key=lambda t: t.capacity)   # mejor ajuste primero


def availability(db: Session, r: Restaurant, day: dt.date, guests: int, zone: Zone | None = None):
    if day < local_today(r):
        return [(t, shift_of(t), False) for t in SLOT_TIMES]
    return [(t, shift_of(t), bool(free_tables(db, r, day, shift_of(t), t, guests, zone)))
            for t in SLOT_TIMES]


def upsert_customer(db: Session, restaurant_id: int, phone: str | None, name: str, notes: str,
                    allergens: list[str], source: str, consent_at: dt.datetime | None) -> Customer | None:
    if not phone:
        return None
    c = db.scalar(select(Customer).where(Customer.restaurant_id == restaurant_id, Customer.phone == phone))
    if c is None:
        c = Customer(restaurant_id=restaurant_id, phone=phone, name=name, source=source, visits=0, no_shows=0)
        db.add(c)
    c.name = name or c.name
    # Las notas se acumulan: un aviso de alergia nunca se borra al repetir cliente
    c.notes = " · ".join(dict.fromkeys(n for n in (c.notes, notes) if n))
    c.allergens = sorted(set(c.allergens or []) | set(allergens))
    if consent_at and c.consent_at is None:
        c.consent_at = consent_at
    return c


def create_booking(db: Session, restaurant_id: int, *, day: dt.date, time: dt.time, guests: int,
                   name: str, phone: str | None, allergens: list[str], notes: str, source: str,
                   zone: Zone | None = None, table_id: int | None = None, walkin: bool = False,
                   consent_at: dt.datetime | None = None) -> Booking:
    # Bloqueo a nivel de local: las reservas de un restaurante se procesan una a una.
    # Con el volumen de un restaurante basta, y evita dobles reservas y exceso de aforo sin reintentos.
    r = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id).with_for_update())
    shift = shift_of(time)
    if shift is None:
        raise DomainError("La hora está fuera de los turnos", 422)
    if day < local_today(r):
        raise DomainError("La fecha ya ha pasado", 422)

    covers = db.scalar(select(func.coalesce(func.sum(Booking.guests), 0)).where(
        Booking.restaurant_id == r.id, Booking.date == day,
        Booking.shift == shift, Booking.status.in_(ACTIVE)))
    if covers + guests > r.covers_per_shift:
        raise DomainError("Aforo completo para ese turno")

    if table_id is not None:
        table = db.scalar(select(RestaurantTable).where(
            RestaurantTable.id == table_id, RestaurantTable.restaurant_id == r.id))
        unavailable = (table is None or table.capacity < guests
                       or (table.zone == Zone.terraza and not r.terrace_open)
                       or table.id in busy_table_ids(db, r.id, day, shift, time))
        if unavailable:
            raise DomainError("La mesa no está disponible para esa hora y número de personas")
    else:
        free = free_tables(db, r, day, shift, time, guests, zone)
        if not free:
            raise DomainError("No queda mesa libre para esa hora")
        table = free[0]

    customer = upsert_customer(db, r.id, phone, name, notes, allergens, source, consent_at)
    booking = Booking(
        restaurant_id=r.id, table=table, customer=customer, date=day, shift=shift, starts_at=time,
        guests=guests, status=S.confirmed, guest_name=name, guest_phone=phone, notes=notes,
        allergens=allergens, source=source, guarantee_required=guests >= r.guarantee_from,
        consent_at=consent_at,
    )
    if walkin:
        booking.status = S.seated
        booking.phase = PHASES[0]
        if customer is not None:
            customer.visits += 1
    db.add(booking)
    return booking


# ---------- Transiciones de reserva ----------

def _move(b: Booking, to: S) -> None:
    if to not in ALLOWED.get(b.status, set()):
        raise DomainError(f"No se puede pasar de «{b.status.value}» a «{to.value}»")
    b.status = to


def _count(b: Booking, field: str) -> None:
    if b.customer is not None:
        setattr(b.customer, field, getattr(b.customer, field) + 1)


def confirm(b: Booking) -> None:
    _move(b, S.confirmed)


def cancel(b: Booking) -> None:
    _move(b, S.cancelled)


def no_show(b: Booking) -> None:
    _move(b, S.no_show)
    _count(b, "no_shows")


def seat(b: Booking) -> None:
    if b.status == S.seated:
        return                       # idempotente: no suma visitas dos veces
    _move(b, S.seated)
    b.phase = PHASES[0]
    _count(b, "visits")


def advance(b: Booking) -> None:
    if b.status != S.seated:
        raise DomainError("La mesa no está en sala")
    i = PHASES.index(b.phase) if b.phase in PHASES else -1
    if i + 1 < len(PHASES):
        b.phase = PHASES[i + 1]
    else:
        _move(b, S.finished)         # al liberar la mesa, la reserva se finaliza: no se borra


ACTIONS = {"confirm": confirm, "seat": seat, "advance": advance, "no-show": no_show, "cancel": cancel}


def log(db: Session, restaurant_id: int, user_id: int | None, action: str, entity: str, entity_id: int | None) -> None:
    db.add(AuditLog(restaurant_id=restaurant_id, user_id=user_id, action=action,
                    entity=entity, entity_id=entity_id))
