import datetime as dt
import enum

from sqlalchemy import (JSON, Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer,
                        String, Text, Time, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Shift(str, enum.Enum):
    comida = "comida"
    cena = "cena"


class Zone(str, enum.Enum):
    salon = "Salón"
    terraza = "Terraza"
    barra = "Barra"


class BookingStatus(str, enum.Enum):
    pending = "pending"
    confirmed = "confirmed"
    seated = "seated"
    finished = "finished"
    cancelled = "cancelled"
    no_show = "no_show"


class Role(str, enum.Enum):
    admin = "admin"
    staff = "staff"


def enum_col(cls):
    # Guarda el valor ("Salón", "pending"...) en VARCHAR con CHECK: sin ENUM nativo, más fácil de migrar
    return Enum(cls, values_callable=lambda e: [m.value for m in e], native_enum=False)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    timezone: Mapped[str] = mapped_column(String(40), default="Europe/Madrid")
    covers_per_shift: Mapped[int] = mapped_column(Integer, default=46)
    guarantee_from: Mapped[int] = mapped_column(Integer, default=6)
    no_show_fee_eur: Mapped[int] = mapped_column(Integer, default=15)
    terrace_open: Mapped[bool] = mapped_column(Boolean, default=True)


class RestaurantTable(Base):
    __tablename__ = "tables"
    __table_args__ = (UniqueConstraint("restaurant_id", "name", name="uq_table_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(40))
    zone: Mapped[Zone] = mapped_column(enum_col(Zone))
    capacity: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ShiftRule(Base):
    # Horario de cada turno en un restaurante. Sin fila, se usan los valores por defecto (services.DEFAULT_RULES)
    __tablename__ = "shift_rules"
    __table_args__ = (UniqueConstraint("restaurant_id", "shift", name="uq_shift_rule"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    shift: Mapped[Shift] = mapped_column(enum_col(Shift))
    first_slot: Mapped[dt.time] = mapped_column(Time)    # primera hora de reserva
    last_slot: Mapped[dt.time] = mapped_column(Time)     # última hora de reserva
    slot_minutes: Mapped[int] = mapped_column(Integer, default=30)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    email: Mapped[str] = mapped_column(String(190), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[Role] = mapped_column(enum_col(Role))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("restaurant_id", "phone", name="uq_customer_phone"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    phone: Mapped[str] = mapped_column(String(9))
    name: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str] = mapped_column(Text, default="")
    allergens: Mapped[list[str]] = mapped_column(JSON, default=lambda: [])   # datos de salud (RGPD art. 9)
    source: Mapped[str] = mapped_column(String(40), default="")
    visits: Mapped[int] = mapped_column(Integer, default=0)
    no_shows: Mapped[int] = mapped_column(Integer, default=0)
    consent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def reliability(self) -> int | None:
        total = self.visits + self.no_shows
        return round(100 * self.visits / total) if total else None


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (Index("ix_booking_day", "restaurant_id", "date", "shift"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"))
    table_id: Mapped[int] = mapped_column(ForeignKey("tables.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date)
    shift: Mapped[Shift] = mapped_column(enum_col(Shift))
    starts_at: Mapped[dt.time] = mapped_column(Time)
    guests: Mapped[int] = mapped_column(Integer)
    status: Mapped[BookingStatus] = mapped_column(enum_col(BookingStatus), default=BookingStatus.confirmed)
    phase: Mapped[str | None] = mapped_column(String(30))
    guest_name: Mapped[str] = mapped_column(String(120))
    guest_phone: Mapped[str | None] = mapped_column(String(9))
    notes: Mapped[str] = mapped_column(Text, default="")
    allergens: Mapped[list[str]] = mapped_column(JSON, default=lambda: [])
    source: Mapped[str] = mapped_column(String(40))
    guarantee_required: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_ref: Mapped[str | None] = mapped_column(String(120))   # id de SetupIntent (Stripe) o pedido (Redsys)
    consent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    table: Mapped[RestaurantTable] = relationship()
    customer: Mapped[Customer | None] = relationship()


class WaitlistEntry(Base):
    __tablename__ = "waitlist"
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date)
    shift: Mapped[Shift] = mapped_column(enum_col(Shift))
    guest_name: Mapped[str] = mapped_column(String(120))
    guest_phone: Mapped[str] = mapped_column(String(9))
    guests: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notified_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    # Pensado como solo escritura: en PostgreSQL, revocar UPDATE y DELETE al usuario de la aplicación
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(60))
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
