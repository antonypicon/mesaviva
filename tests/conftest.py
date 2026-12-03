import os
import tempfile

# Variables de entorno antes de importar la app
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.gettempdir()}/mesaviva_test.db"
os.environ["JWT_SECRET"] = "clave-solo-para-pruebas-no-usar-en-produccion"
os.environ["REGISTER_MAX_PER_HOUR"] = "1000"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.models  # noqa: E402,F401  (registra los modelos en Base.metadata)
from app.db import Base, engine  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(fastapi_app) as c:
        yield c
