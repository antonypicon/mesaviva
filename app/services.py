import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .models import (AuditLog, Booking, BookingStatus as S, Customer, Restaurant, RestaurantTable,
                     Shift, ShiftRule, Zone)

ACTIVE = (S.pending, S.confirmed, S.seated)          # estados que ocupan mesa y aforo
PHASES = ["Entrantes", "Principales", "Postre / Cuenta"]
DURATION_MIN = 90                                    # duración media de una mesa
SLOT_CHOICES = (15, 30, 60)                          # intervalos permitidos entre horas de reserva
SHIFT_NAMES = {Shift.comida: "comida", Shift.cena: "cena"}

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


@dataclass(frozen=True)
class Rule:
    """Horario de un turno: primera y última hora de reserva, intervalo entre horas y si está abierto."""
    shift: Shift
    first_slot: dt.time
    last_slot: dt.time
    slot_minutes: int
    active: bool


# Horarios de un restaurante que todavía no los ha personalizado
DEFAULT_RULES = {
    Shift.comida: Rule(Shift.comida, dt.time(13, 30), dt.time(15, 30), 30, True),
    Shift.cena: Rule(Shift.cena, dt.time(20, 30), dt.time(22, 30), 30, True),
}


def _minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


# ---------- Horarios de turno ----------

def load_rules(db: Session, restaurant_id: int) -> dict[Shift, Rule]:
    rules = dict(DEFAULT_RULES)
    for row in db.scalars(select(ShiftRule).where(ShiftRule.restaurant_id == restaurant_id)):
        rules[row.shift] = Rule(row.shift, row.first_slot, row.last_slot, row.slot_minutes, row.active)
    return rules


def slot_times(rule: Rule) -> list[dt.time]:
    out, cur, end = [], _minutes(rule.first_slot), _minutes(rule.last_slot)
    while cur <= end:
        out.append(dt.time(cur // 60, cur % 60))
        cur += rule.slot_minutes
    return out


def shift_of(t: dt.time, rules: dict[Shift, Rule]) -> Shift | None:
    for rule in rules.values():
        if rule.active and rule.first_slot <= t <= rule.last_slot:
            return rule.shift
    return None


def check_rule(db: Session, restaurant_id: int, rule: Rule) -> None:
    if rule.first_slot >= rule.last_slot:
        raise DomainError("La primera reserva debe ser anterior a la última", 422)
    if rule.slot_minutes not in SLOT_CHOICES:
        raise DomainError("El intervalo debe ser de 15, 30 o 60 minutos", 422)
    if not rule.active:
        return
    for other in load_rules(db, restaurant_id).values():
        if other.shift == rule.shift or not other.active:
            continue
        if rule.first_slot <= other.last_slot and other.first_slot <= rule.last_slot:
            raise DomainError(f"Este turno se solapa con el de {SHIFT_NAMES[other.shift]}", 422)


def conflicting_bookings(db: Session, r: Restaurant, rule: Rule) -> int:
    """Reservas futuras activas que quedarían fuera de este turno si se guarda el horario."""
    q = select(func.count(Booking.id)).where(
        Booking.restaurant_id == r.id, Booking.shift == rule.shift,
        Booking.date >= local_today(r), Booking.status.in_(ACTIVE))
    if rule.active:
        q = q.where(or_(Booking.starts_at < rule.first_slot, Booking.starts_at > rule.last_slot))
    return db.scalar(q) or 0


# ---------- Tiempo local del restaurante ----------

def local_now(r: Restaurant) -> dt.datetime:
    return dt.datetime.now(ZoneInfo(r.timezone))


def local_today(r: Restaurant) -> dt.date:
    return local_now(r).date()


def is_past(r: Restaurant, day: dt.date, t: dt.time) -> bool:
    now = local_now(r)
    if day != now.date():
        return day < now.date()
    return _minutes(t) <= now.hour * 60 + now.minute


# ---------- Mesas y disponibilidad ----------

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
    """Horas de reserva de los turnos abiertos. Las horas ya pasadas salen como no disponibles."""
    rules = load_rules(db, r.id)
    out = []
    for rule in rules.values():
        if not rule.active:
            continue
        for t in slot_times(rule):
            ok = not is_past(r, day, t) and bool(free_tables(db, r, day, rule.shift, t, guests, zone))
            out.append((t, rule.shift, ok))
    return sorted(out, key=lambda x: x[0])


def ensure_table_name_free(db: Session, restaurant_id: int, name: str, exclude_id: int | None = None) -> None:
    q = select(RestaurantTable.id).where(
        RestaurantTable.restaurant_id == restaurant_id,
        func.lower(RestaurantTable.name) == name.lower(),
    )
    if exclude_id is not None:
        q = q.where(RestaurantTable.id != exclude_id)
    if db.scalar(q.limit(1)) is not None:
        raise DomainError("Ya existe una mesa con ese nombre")


def future_bookings(db: Session, r: Restaurant, table_id: int, *, more_than: int | None = None) -> int:
    """Reservas activas de esta mesa desde hoy; con more_than, solo las de más personas que ese número."""
    q = select(func.count(Booking.id)).where(
        Booking.table_id == table_id, Booking.date >= local_today(r), Booking.status.in_(ACTIVE))
    if more_than is not None:
        q = q.where(Booking.guests > more_than)
    return db.scalar(q) or 0


# ---------- Clientes y reservas ----------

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
    rules = load_rules(db, r.id)
    shift = shift_of(time, rules)
    if shift is None:
        raise DomainError("La hora está fuera de los turnos", 422)
    if day < local_today(r):
        raise DomainError("La fecha ya ha pasado", 422)
    # Un walk-in es alguien que entra ahora mismo; una reserva no puede apuntar a una hora ya pasada
    if not walkin and is_past(r, day, time):
        raise DomainError("La hora ya ha pasado", 422)

    covers = db.scalar(select(func.coalesce(func.sum(Booking.guests), 0)).where(
        Booking.restaurant_id == r.id, Booking.date == day,
        Booking.shift == shift, Booking.status.in_(ACTIVE)))
    if covers + guests > r.covers_per_shift:
        raise DomainError("Aforo completo para ese turno")

    if table_id is not None:
        table = db.scalar(select(RestaurantTable).where(
            RestaurantTable.id == table_id, RestaurantTable.restaurant_id == r.id))
        unavailable = (table is None or not table.active or table.capacity < guests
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


# ---------- Alta de restaurantes ----------

def slugify(text: str) -> str:
    base = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:60].strip("-")
    return base or "restaurante"


def unique_slug(db: Session, name: str) -> str:
    base = slugify(name)
    slug, n = base, 2
    while db.scalar(select(Restaurant.id).where(Restaurant.slug == slug)) is not None:
        slug = f"{base}-{n}"
        n += 1
    return slug
