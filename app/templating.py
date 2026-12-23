from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import get_settings

BASE_DIR = Path(__file__).resolve().parent

templates = Jinja2Templates(directory=BASE_DIR / "templates")

ROLE_LABELS = {
    "owner": "Владелец",
    "inspector": "Супервайзер",
    "worker": "Исполнитель",
}
templates.env.globals["role_label"] = lambda role: ROLE_LABELS.get(role, role)


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
):
    """Рендер шаблона с общим контекстом: настройки, текущий пользователь, CSRF."""
    ctx: dict[str, Any] = {"settings": get_settings()}
    user = getattr(request.state, "user", None)
    session = getattr(request.state, "session", None)
    if user is not None:
        ctx["user"] = user
        if session is not None:
            ctx["csrf_token"] = session.csrf_token
    if context:
        ctx.update(context)
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx,
        status_code=status_code,
    )
