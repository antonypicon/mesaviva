import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.routes import auth_router, public_router, staff_router
from app.services import DomainError

app = FastAPI(title="MesaViva API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.getenv("CORS_ORIGINS", "").split(",") if o],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth_router)
app.include_router(public_router)
app.include_router(staff_router)


@app.exception_handler(DomainError)
async def domain_error_handler(_: Request, exc: DomainError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


# La interfaz web va al final, después de las rutas de la API
app.mount("/", StaticFiles(directory="static", html=True), name="web")