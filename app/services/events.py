import uuid

from sqlalchemy.orm import Session

from app.models import Event


def track_event(
    db: Session,
    name: str,
    *,
    workspace_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    meta: dict | None = None,
) -> Event:
    """Событие воронки: регистрация → шаблон → проверка → задача.

    Пишется в той же транзакции, что и действие (commit делает вызывающий).
    """
    event = Event(
        name=name,
        workspace_id=workspace_id,
        user_id=user_id,
        meta=meta or {},
    )
    db.add(event)
    return event
