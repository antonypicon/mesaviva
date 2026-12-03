# MesaViva

Gestión de sala y reservas para restaurantes. Incluye una API con FastAPI, un panel web para el personal y un widget público de reservas para cada restaurante.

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

Abre `.env` y cambia como mínimo `JWT_SECRET` (genera una clave con `python -c "import secrets; print(secrets.token_urlsafe(32))"`), `ADMIN_EMAIL` y `ADMIN_PASSWORD`.

## Puesta en marcha

```bash
python seed.py                   # crea la base de datos, un restaurante de ejemplo, sus mesas y un admin
uvicorn app.main:app --reload
```

- Panel del personal: http://127.0.0.1:8000/
- Widget de reservas de un restaurante: http://127.0.0.1:8000/#reservar/<slug>
- Documentación interactiva de la API: http://127.0.0.1:8000/docs

Si ya tenías una base de datos de una versión anterior, vuelve a ejecutar `python seed.py`: crea las tablas nuevas (horarios de turno) sin tocar los datos existentes. Para empezar de cero, borra `mesaviva.db` y ejecuta `python seed.py` otra vez.

## Dueños de restaurante

Cualquiera puede crear una cuenta de restaurante desde la pantalla de entrada ("Crea tu cuenta") o con la API:

```bash
curl -X POST http://127.0.0.1:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"restaurant_name": "Mi Restaurante", "email": "dueno@ejemplo.es", "password": "una-contraseña-larga"}'
```

La cuenta nueva es de administrador del restaurante, con turnos de comida (13:30–15:30) y cena (20:30–22:30) por defecto y sin mesas. El dueño configura después sus mesas y turnos desde la pestaña **Configuración**. El registro está limitado a 5 cuentas por hora desde cada conexión (variable `REGISTER_MAX_PER_HOUR`).

## Configuración: mesas y turnos (solo administrador)

- **Turnos:** para comida y cena se pueden cambiar la primera y la última hora de reserva, el intervalo entre horas (15, 30 o 60 minutos) y abrir o cerrar el turno. Dos turnos abiertos no pueden solaparse. No se puede cambiar un horario si deja fuera reservas futuras.
- **Mesas:** se pueden añadir, renombrar, cambiar de zona y de capacidad, y desactivar. Los nombres de mesa no se repiten dentro del mismo restaurante. Una mesa con reservas futuras no se puede desactivar ni reducir por debajo de esas reservas.

El personal puede ver la configuración, pero no cambiarla.

Los turnos son dos: comida y cena. Si necesitas más turnos (desayuno, merienda), hay que cambiar el tipo de dato `Shift` y añadir una migración.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Estructura

```
.
├── app/
│   ├── main.py          # aplicación FastAPI, CORS y archivos estáticos
│   ├── routes.py        # endpoints: registro, login, widget público, sala, mesas y turnos
│   ├── services.py      # reglas de negocio: horarios, disponibilidad, aforo, estados
│   ├── models.py        # modelos SQLAlchemy
│   ├── schemas.py       # validación con Pydantic
│   ├── security.py      # JWT, contraseñas y roles
│   └── db.py            # conexión a la base de datos y carga de .env
├── static/
│   └── index.html       # panel del personal y widget público
├── tests/               # pruebas de la API
├── seed.py              # datos iniciales (desarrollo)
├── requirements.txt
├── requirements-dev.txt
└── .env.example         # plantilla de variables de entorno
```

## Notas de seguridad

- El archivo `.env` está en `.gitignore`. Nunca lo subas a git. Si una clave llega a subirse por error, cámbiala cuanto antes: `JWT_SECRET` invalida todas las sesiones, y la contraseña del admin debe cambiarse también. Borrarla en un commit posterior no basta, porque sigue en el historial.
- Antes de producción, pendiente: PostgreSQL, HTTPS, Alembic para las migraciones (en lugar de `create_all`), límite de intentos en el login, límite de peticiones y anti-bot en el endpoint público, y verificación del correo al registrarse.
- El límite de registros por IP vive en memoria del proceso: con varios procesos o detrás de un proxy hay que usar Redis o el límite del proxy.
- La base de datos de desarrollo (`*.db`) no se versiona.
