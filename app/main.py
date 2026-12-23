from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.routers import public

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Аудит-Lite · Клининг",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.include_router(public.router)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
