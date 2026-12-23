from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.deps import AuthRequired
from app.routers import auth, dashboard, inspections, photos, points, public, tasks, team
from app.routers import templates as templates_router
from app.templating import render

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Аудит-Lite Клининг",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.include_router(public.router)
app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(tasks.router)
app.include_router(team.router)
app.include_router(points.router)
app.include_router(templates_router.router)
app.include_router(inspections.router)
app.include_router(photos.router)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse(url="/login", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code in (403, 404) and not request.url.path.startswith("/api/"):
        if exc.status_code == 404:
            message = "Страница не найдена или недоступна."
        else:
            message = "Недостаточно прав для этого действия."
        return render(
            request,
            "error.html",
            {"status_code": exc.status_code, "message": message},
            status_code=exc.status_code,
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
