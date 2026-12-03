"""Crea las tablas (solo desarrollo), el restaurante de ejemplo, sus mesas y un admin.

Uso: ADMIN_EMAIL=... ADMIN_PASSWORD=... JWT_SECRET=... python seed.py
En producción, las tablas se crean con Alembic, no con create_all.
"""
import os

from sqlalchemy import select

from app.db import Base, SessionLocal, engine
from app.models import Restaurant, RestaurantTable, Role, User, Zone
from app.security import hash_password

TABLES = [
    ("Mesa 1", "Salón", 2), ("Mesa 2", "Salón", 4), ("Mesa 3", "Salón", 4),
    ("Mesa 4", "Salón", 6), ("Mesa 5", "Salón", 4), ("Mesa 6", "Salón", 8),
    ("Terraza 1", "Terraza", 2), ("Terraza 2", "Terraza", 4),
    ("Terraza 3", "Terraza", 4), ("Terraza 4", "Terraza", 4),
    ("Barra 1", "Barra", 2), ("Barra 2", "Barra", 2),
]


def main() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.scalar(select(Restaurant).where(Restaurant.slug == "taberna-atlantica")):
            print("La semilla ya existe")
            return
        r = Restaurant(slug="taberna-atlantica", name="Taberna Atlántica",
                       covers_per_shift=46, guarantee_from=6, no_show_fee_eur=15)
        db.add(r)
        db.flush()
        for name, zone, capacity in TABLES:
            db.add(RestaurantTable(restaurant_id=r.id, name=name, zone=Zone(zone), capacity=capacity))
        db.add(User(restaurant_id=r.id, email=os.environ["ADMIN_EMAIL"].lower(),
                    password_hash=hash_password(os.environ["ADMIN_PASSWORD"]), role=Role.admin))
        db.commit()
        print("Restaurante, mesas y admin creados")


if __name__ == "__main__":
    main()
