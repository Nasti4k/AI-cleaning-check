"""Машина состояний задачи (ТЗ, п. 6.2): open → in_progress → closed, reopen."""

from datetime import UTC, datetime

from app.enums import TaskStatus

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    TaskStatus.OPEN: frozenset({TaskStatus.IN_PROGRESS, TaskStatus.CLOSED}),
    TaskStatus.IN_PROGRESS: frozenset({TaskStatus.CLOSED}),
    TaskStatus.CLOSED: frozenset({TaskStatus.IN_PROGRESS}),
}


def can_transition(
    current: str,
    new: str,
    *,
    has_after_photo: bool = False,
) -> bool:
    """Разрешён ли переход. В closed — только при наличии фото «после»."""
    if new == TaskStatus.CLOSED and not has_after_photo:
        return False
    return new in ALLOWED_TRANSITIONS.get(current, frozenset())


def is_reopen(current: str, new: str) -> bool:
    return current == TaskStatus.CLOSED and new == TaskStatus.IN_PROGRESS


def is_overdue(
    due_at: datetime,
    status: str,
    now: datetime | None = None,
) -> bool:
    """Просрочка вычисляется: due_at < now и задача не закрыта."""
    if status == TaskStatus.CLOSED:
        return False
    current = now or datetime.now(UTC)
    if due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return due_at < current
