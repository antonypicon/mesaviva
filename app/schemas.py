import datetime as dt
import re
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import BookingStatus, Shift, Zone

# Los 14 alérgenos de declaración obligatoria (Reglamento UE 1169/2011)
ALLERGENS = {"Gluten", "Crustáceos", "Huevo", "Pescado", "Cacahuetes", "Soja", "Lácteos",
             "Frutos de cáscara", "Apio", "Mostaza", "Sésamo", "Sulfitos", "Altramuces", "Moluscos"}

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def clean_phone(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    digits = re.sub(r"\D", "", value)
    if digits.startswith("34") and len(digits) == 11:
        digits = digits[2:]
    if not re.fullmatch(r"[5-9]\d{8}", digits):
        raise ValueError("Teléfono español no válido")
    return digits


def required_phone(value: str) -> str:
    phone = clean_phone(value)
    if phone is None:
        raise ValueError("El teléfono es obligatorio")
    return phone


def clean_allergens(values: list[str]) -> list[str]:
    unknown = set(values) - ALLERGENS
    if unknown:
        raise ValueError(f"Alérgenos no reconocidos: {', '.join(sorted(unknown))}")
    return sorted(set(values))


def clean_email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 190 or not EMAIL_RE.fullmatch(value):
        raise ValueError("Correo no válido")
    return value


def clean_password(value: str) -> str:
    # bcrypt no admite contraseñas de más de 72 bytes
    if len(value.encode()) > 72:
        raise ValueError("La contraseña no puede superar los 72 bytes")
    return value


def clean_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except Exception:
        raise ValueError("Zona horaria no válida")
    return value


def clean_table_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("El nombre de la mesa es obligatorio")
    return value


class LoginIn(BaseModel):
    email: str
    password: str = Field(min_length=8)

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        return clean_password(v)


class RegisterIn(BaseModel):
    restaurant_name: str = Field(min_length=2, max_length=120)
    email: str
    password: str = Field(min_length=10)
    timezone: str = "Europe/Madrid"

    @field_validator("restaurant_name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2:
            raise ValueError("El nombre del restaurante es demasiado corto")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        return clean_password(v)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        return clean_timezone(v)


class ShiftIn(BaseModel):
    first_slot: dt.time
    last_slot: dt.time
    slot_minutes: int
    active: bool = True


class ShiftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    shift: Shift
    first_slot: dt.time
    last_slot: dt.time
    slot_minutes: int
    active: bool


class TableIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    zone: Zone
    capacity: int = Field(ge=1, le=20)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return clean_table_name(v)


class TableUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    zone: Zone | None = None
    capacity: int | None = Field(default=None, ge=1, le=20)
    active: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return clean_table_name(v)


class TableOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    zone: Zone
    capacity: int
    active: bool


class PublicBookingIn(BaseModel):
    date: dt.date
    time: dt.time
    guests: int = Field(ge=1, le=8)              # más de 8 se gestiona por teléfono
    zone: Zone | None = None
    name: str = Field(min_length=2, max_length=120)
    phone: str
    allergens: list[str] = Field(default_factory=list, max_length=14)
    notes: str = Field(default="", max_length=200)
    consent_rgpd: Literal[True]                  # el cliente debe marcar la casilla; nunca premarcada

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return required_phone(v)

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, v: list[str]) -> list[str]:
        return clean_allergens(v)


class StaffBookingIn(BaseModel):
    date: dt.date
    time: dt.time
    guests: int = Field(ge=1, le=12)
    table_id: int
    name: str = Field(min_length=1, max_length=120)
    phone: str | None = None
    allergens: list[str] = Field(default_factory=list, max_length=14)
    notes: str = Field(default="", max_length=200)
    walkin: bool = False

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return clean_phone(v)

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, v: list[str]) -> list[str]:
        return clean_allergens(v)


class WaitlistIn(BaseModel):
    date: dt.date
    shift: Shift
    name: str = Field(min_length=1, max_length=120)
    guests: int = Field(ge=1, le=12)
    phone: str

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return required_phone(v)


class TerraceIn(BaseModel):
    terrace_open: bool


class AvailabilitySlot(BaseModel):
    time: dt.time
    shift: Shift
    available: bool


class BookingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    table_id: int
    date: dt.date
    shift: Shift
    time: dt.time = Field(validation_alias="starts_at")
    guests: int
    status: BookingStatus
    phase: str | None
    guest_name: str
    guest_phone: str | None
    notes: str
    allergens: list[str]
    source: str
    guarantee_required: bool


class WaitlistOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    date: dt.date
    shift: Shift
    guest_name: str
    guest_phone: str
    guests: int
    notified_at: dt.datetime | None


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    phone: str
    notes: str
    allergens: list[str]
    source: str
    visits: int
    no_shows: int
    reliability: int | None


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int | None
    action: str
    entity: str
    entity_id: int | None
    at: dt.datetime
