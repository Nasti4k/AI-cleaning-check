from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import get_settings

BASE_DIR = Path(__file__).resolve().parent
MSK = timezone(timedelta(hours=3))

templates = Jinja2Templates(directory=BASE_DIR / "templates")

ROLE_LABELS = {
    "owner": "Владелец",
    "inspector": "Супервайзер",
    "worker": "Исполнитель",
}
TASK_STATUS_LABELS = {
    "open": "Открыта",
    "in_progress": "В работе",
    "closed": "Закрыта",
}
templates.env.globals["role_label"] = lambda role: ROLE_LABELS.get(role, role)
templates.env.globals["task_status_label"] = lambda status: TASK_STATUS_LABELS.get(status, status)


def msk_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(MSK).strftime("%d.%m.%Y %H:%M")


def msk_short(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(MSK).strftime("%d.%m, %H:%M")


def msk_date(value: date | datetime | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(MSK).date()
    return value.strftime("%d.%m.%Y")


templates.env.filters["msk"] = msk_datetime
templates.env.filters["msk_short"] = msk_short
templates.env.filters["date_ru"] = msk_date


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
