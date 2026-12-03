import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import routes
from app.db import SessionLocal
from app.models import Restaurant, Role, User
from app.security import hash_password


def register(client, name="Taberna Test", email="owner@test.com", password="contraseña-larga-123"):
    return client.post("/api/auth/register", json={
        "restaurant_name": name, "email": email, "password": password, "timezone": "Europe/Madrid"})


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def madrid_today():
    return dt.datetime.now(ZoneInfo("Europe/Madrid")).date()


def booking_body(day, time="13:30", guests=3, name="Ana García"):
    return {"date": day, "time": time, "guests": guests, "zone": "Salón", "name": name,
            "phone": "612345678", "allergens": [], "notes": "", "consent_rgpd": True}


@pytest.fixture()
def owner(client):
    res = register(client)
    assert res.status_code == 201, res.text
    body = res.json()
    return {"token": body["access_token"], "slug": body["restaurant_slug"]}


def new_table(client, token, name="Mesa 1", zone="Salón", capacity=4):
    res = client.post("/api/staff/tables", headers=auth(token),
                      json={"name": name, "zone": zone, "capacity": capacity})
    assert res.status_code == 201, res.text
    return res.json()


# ---------- Registro ----------

def test_register_creates_owner_and_restaurant(client):
    res = register(client)
    assert res.status_code == 201
    token = res.json()["access_token"]
    me = client.get("/api/staff/me", headers=auth(token)).json()
    assert me["role"] == "admin"
    assert me["restaurant"] == "Taberna Test"
    assert me["slug"] == res.json()["restaurant_slug"] == "taberna-test"


def test_registered_owner_can_log_in(client):
    register(client)
    res = client.post("/api/auth/login", json={"email": "owner@test.com", "password": "contraseña-larga-123"})
    assert res.status_code == 200 and res.json()["access_token"]


def test_register_rejects_duplicate_email(client):
    assert register(client).status_code == 201
    assert register(client, name="Otro local").status_code == 409


def test_register_gives_unique_slugs_to_same_name(client):
    a = register(client, email="a@test.com").json()["restaurant_slug"]
    b = register(client, email="b@test.com").json()["restaurant_slug"]
    assert a != b and b.startswith(a)


def test_register_validates_email_and_password(client):
    assert register(client, email="no-es-correo").status_code == 422
    assert register(client, password="corta").status_code == 422
    assert register(client, password="x" * 73).status_code == 422   # bcrypt: máximo 72 bytes


def test_register_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(routes, "REGISTER_MAX_PER_HOUR", 2)
    routes._register_hits.clear()
    assert register(client, email="1@test.com").status_code == 201
    assert register(client, email="2@test.com").status_code == 201
    assert register(client, email="3@test.com").status_code == 429


def test_public_info_returns_restaurant_name(client, owner):
    info = client.get(f"/api/public/{owner['slug']}/info").json()
    assert info["name"] == "Taberna Test"


# ---------- Mesas ----------

def test_owner_creates_renames_and_deactivates_tables(client, owner):
    h = auth(owner["token"])
    table = new_table(client, owner["token"])
    dup = client.post("/api/staff/tables", headers=h, json={"name": "mesa 1", "zone": "Barra", "capacity": 2})
    assert dup.status_code == 409                       # el nombre no distingue mayúsculas

    res = client.put(f"/api/staff/tables/{table['id']}", headers=h, json={"name": "5"})
    assert res.status_code == 200 and res.json()["name"] == "5"
    assert [t["name"] for t in client.get("/api/staff/tables", headers=h).json()] == ["5"]

    assert client.put(f"/api/staff/tables/{table['id']}", headers=h, json={"active": False}).status_code == 200
    assert client.get("/api/staff/tables", headers=h).json() == []
    inactive = client.get("/api/staff/tables?include_inactive=true", headers=h).json()
    assert len(inactive) == 1 and inactive[0]["active"] is False


def test_table_with_future_bookings_cannot_be_deactivated_or_shrunk(client, owner):
    h = auth(owner["token"])
    table = new_table(client, owner["token"], capacity=4)
    booked = client.post(f"/api/public/{owner['slug']}/bookings",
                         json=booking_body((madrid_today() + dt.timedelta(days=3)).isoformat()))
    assert booked.status_code == 201, booked.text

    assert client.put(f"/api/staff/tables/{table['id']}", headers=h, json={"capacity": 2}).status_code == 409
    assert client.put(f"/api/staff/tables/{table['id']}", headers=h, json={"active": False}).status_code == 409


def test_owner_cannot_touch_another_restaurants_tables(client):
    a = register(client, name="Local A", email="a@test.com").json()
    b = register(client, name="Local B", email="b@test.com").json()
    table = new_table(client, a["access_token"])
    res = client.put(f"/api/staff/tables/{table['id']}", headers=auth(b["access_token"]), json={"name": "Robada"})
    assert res.status_code == 404


def test_staff_cannot_change_tables_or_shifts(client, owner):
    with SessionLocal() as db:
        r = db.scalar(select(Restaurant).where(Restaurant.slug == owner["slug"]))
        db.add(User(restaurant_id=r.id, email="staff@test.com",
                    password_hash=hash_password("contraseña-personal-1"), role=Role.staff))
        db.commit()
    login = client.post("/api/auth/login", json={"email": "staff@test.com", "password": "contraseña-personal-1"})
    h = auth(login.json()["access_token"])
    assert client.post("/api/staff/tables", headers=h,
                       json={"name": "Mesa X", "zone": "Salón", "capacity": 2}).status_code == 403
    assert client.put("/api/staff/shifts/comida", headers=h,
                      json={"first_slot": "12:00", "last_slot": "14:00", "slot_minutes": 30}).status_code == 403
    assert client.get("/api/staff/shifts", headers=h).status_code == 200


# ---------- Turnos ----------

def test_owner_changes_shift_hours_and_widget_follows(client, owner):
    res = client.put("/api/staff/shifts/comida", headers=auth(owner["token"]),
                     json={"first_slot": "12:00", "last_slot": "14:00", "slot_minutes": 60, "active": True})
    assert res.status_code == 200, res.text
    new_table(client, owner["token"], capacity=4)
    day = (madrid_today() + dt.timedelta(days=3)).isoformat()
    slots = client.get(f"/api/public/{owner['slug']}/availability", params={"date": day, "guests": 2}).json()
    assert [s["time"][:5] for s in slots if s["shift"] == "comida"] == ["12:00", "13:00", "14:00"]
    outside = client.post(f"/api/public/{owner['slug']}/bookings", json=booking_body(day, time="14:30", guests=2))
    assert outside.status_code == 422


def test_shifts_cannot_overlap(client, owner):
    res = client.put("/api/staff/shifts/cena", headers=auth(owner["token"]),
                     json={"first_slot": "15:00", "last_slot": "23:00", "slot_minutes": 30})
    assert res.status_code == 422
    assert "solapa" in res.json()["detail"]


def test_shift_change_blocked_when_bookings_would_fall_outside(client, owner):
    new_table(client, owner["token"], capacity=4)
    day = (madrid_today() + dt.timedelta(days=3)).isoformat()
    assert client.post(f"/api/public/{owner['slug']}/bookings", json=booking_body(day)).status_code == 201
    res = client.put("/api/staff/shifts/comida", headers=auth(owner["token"]),
                     json={"first_slot": "14:00", "last_slot": "15:30", "slot_minutes": 30})
    assert res.status_code == 409


def test_past_times_today_rejected_for_bookings_but_not_walkins(client, owner):
    h = auth(owner["token"])
    table = new_table(client, owner["token"], capacity=4)
    # Primero se cierra la cena, que si no se solaparía con la comida de medianoche
    assert client.put("/api/staff/shifts/cena", headers=h,
                      json={"first_slot": "20:30", "last_slot": "22:30", "slot_minutes": 30,
                            "active": False}).status_code == 200
    # Un turno que abre a medianoche: cualquier hora de hoy ya ha pasado
    assert client.put("/api/staff/shifts/comida", headers=h,
                      json={"first_slot": "00:00", "last_slot": "23:00", "slot_minutes": 60}).status_code == 200
    today = madrid_today().isoformat()

    pub = client.post(f"/api/public/{owner['slug']}/bookings", json=booking_body(today, time="00:00", guests=2))
    assert pub.status_code == 422

    walk = client.post("/api/staff/bookings", headers=h, json={
        "date": today, "time": "00:00", "guests": 2, "table_id": table["id"],
        "name": "Cliente de paso", "phone": None, "allergens": [], "notes": "", "walkin": True})
    assert walk.status_code == 201, walk.text


def test_availability_hides_closed_shifts(client, owner):
    assert client.put("/api/staff/shifts/cena", headers=auth(owner["token"]),
                      json={"first_slot": "20:30", "last_slot": "22:30", "slot_minutes": 30,
                            "active": False}).status_code == 200
    new_table(client, owner["token"], capacity=4)
    day = (madrid_today() + dt.timedelta(days=3)).isoformat()
    slots = client.get(f"/api/public/{owner['slug']}/availability", params={"date": day, "guests": 2}).json()
    assert slots and all(s["shift"] == "comida" for s in slots)
