from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_user
from app.enums import UserRole
from app.models import Task, User
from app.templating import render

router = APIRouter(prefix="/app")


@router.get("", response_class=HTMLResponse)
def dashboard(
    request: Request,
    user: Annotated[User, Depends(require_user)],
):
    if user.role == UserRole.WORKER:
        return RedirectResponse(url="/app/tasks", status_code=303)
    return render(request, "app/dashboard.html")


@router.get("/tasks", response_class=HTMLResponse)
def tasks_list(
    request: Request,
    user: Annotated[User, Depends(require_user)],
    db: Annotated[Session, Depends(get_db)],
) -> HTMLResponse:
    query = select(Task).where(Task.workspace_id == user.workspace_id)
    if user.role == UserRole.WORKER:
        query = query.where(Task.assignee_id == user.id)
    tasks = db.scalars(query.order_by(Task.created_at.desc())).all()
    return render(request, "app/tasks.html", {"tasks": tasks})
