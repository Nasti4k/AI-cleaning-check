"""Матрица прав из ТЗ: три фиксированные роли, без гибких ACL."""

import uuid

from app.enums import UserRole

# Действия, доступные owner и inspector (операционная работа).
OPS_ACTIONS = {
    "templates.manage",
    "points.manage",
    "inspections.manage",
    "tasks.view_all",
    "tasks.work_any",
    "tasks.reopen",
    "reports.view",
    "analytics.view",
}


def can(
    user,
    action: str,
    *,
    workspace_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
) -> bool:
    """Чистая проверка прав. Чужой workspace — всегда False."""
    if user is None or not getattr(user, "is_active", False):
        return False
    if workspace_id is not None and user.workspace_id != workspace_id:
        return False

    if action == "team.manage":
        return user.role == UserRole.OWNER
    if action in OPS_ACTIONS:
        return user.role in (UserRole.OWNER, UserRole.INSPECTOR)
    if action in ("tasks.view", "tasks.work"):
        if user.role in (UserRole.OWNER, UserRole.INSPECTOR):
            return True
        if user.role == UserRole.WORKER:
            return assignee_id is not None and assignee_id == user.id
    return False
