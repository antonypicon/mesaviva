# MesaViva

Gestión de sala y reservas para restaurantes. Incluye una API con FastAPI, un panel web para el personal y un widget público de reservas.

## Requisitos

- Python 3.11 o superior
- PostgreSQL (opcional; en desarrollo se usa SQLite)

## Instalación

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
```

Abre `.env` y revisa como mínimo `JWT_SECRET`, `ADMIN_EMAIL` y `ADMIN_PASSWORD`.

## Puesta en marcha

```bash
python seed.py                   # crea la base de datos, el restaurante, las mesas y el admin
uvicorn app.main:app --reload
```

- Panel del personal: http://127.0.0.1:8000/
- Widget de reservas: http://127.0.0.1:8000/#reservar
- Documentación interactiva de la API: http://127.0.0.1:8000/docs

Para empezar de cero, borra `mesaviva.db` y vuelve a ejecutar `python seed.py`.

## Estructura

```
.
├── app/
│   ├── main.py          # aplicación FastAPI, CORS y archivos estáticos
│   ├── routes.py        # endpoints: login, widget público y sala
│   ├── services.py      # reglas de negocio: disponibilidad, aforo, estados
│   ├── models.py        # modelos SQLAlchemy
│   ├── schemas.py       # validación con Pydantic
│   ├── security.py      # JWT, contraseñas y roles
│   └── db.py            # conexión a la base de datos
├── static/
│   └── index.html       # interfaz web
├── seed.py              # datos iniciales
├── requirements.txt
└── .env.example         # plantilla de variables de entorno
```

## Notas de seguridad

- El archivo `.env` está en `.gitignore`. Nunca lo subas a git.
- Si una clave llega a subirse por error, cámbiala cuanto antes: `JWT_SECRET` para invalidar todas las sesiones y la contraseña del admin. Borrarla en un commit posterior no basta, porque sigue en el historial.
- Antes de producción: usa PostgreSQL, HTTPS, Alembic para las migraciones (en lugar de `create_all`) y límites de peticiones en el endpoint público.
# mesaviva
