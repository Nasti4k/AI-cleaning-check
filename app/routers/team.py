import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_roles
from app.enums import UserRole
from app.models import Inspection, Task, User, UserSession
from app.schemas import EMAIL_RE
from app.security import hash_password, require_csrf
from app.services.events import track_event
from app.templating import render

router = APIRouter(prefix="/app/team")
Owner = Annotated[User, Depends(require_roles("owner"))]
Db = Annotated[Session, Depends(get_db)]

TEAM_ERRORS = {
    "name": "Укажите имя",
    "email": "Укажите корректный email",
    "password": "Пароль — минимум 8 символов",
}


@router.get("", response_class=HTMLResponse)
def team_page(request: Request, user: Owner, db: Db):
    members = db.scalars(
        select(User).where(User.workspace_id == user.workspace_id).order_by(User.created_at)
    ).all()
    return render(
        request,
        "app/team.html",
        {
            "members": members,
            "errors": {},
            "form": {},
            "error": request.query_params.get("error"),
        },
        status_code=400 if request.query_params.get("error") else 200,
    )


@router.post("")
def team_add(
    request: Request,
    user: Owner,
    db: Db,
    csrf_token: str = Form(""),
    name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
):
    require_csrf(request, csrf_token)
    form = {"name": name.strip()[:200], "email": email.strip().lower()[:255]}
    errors: dict[str, str] = {}
    if not form["name"]:
        errors["name"] = TEAM_ERRORS["name"]
    if not EMAIL_RE.match(form["email"]):
        errors["email"] = TEAM_ERRORS["email"]
    if len(password) < 8:
        errors["password"] = TEAM_ERRORS["password"]
    if not errors and db.scalar(select(User).where(User.email == form["email"])) is not None:
        errors["email"] = "Пользователь с таким email уже зарегистрирован"

    if errors:
        members = db.scalars(
            select(User).where(User.workspace_id == user.workspace_id).order_by(User.created_at)
        ).all()
        return render(
            request,
            "app/team.html",
            {"members": members, "errors": errors, "form": form},
            status_code=400,
        )

    member = User(
        workspace_id=user.workspace_id,
        email=form["email"],
        password_hash=hash_password(password),
        name=form["name"],
        role=UserRole.WORKER,
    )
    db.add(member)
    db.flush()
    track_event(
        db,
        "member_added",
        workspace_id=user.workspace_id,
        user_id=user.id,
        meta={"member_id": str(member.id), "role": UserRole.WORKER},
    )
    db.commit()
    return RedirectResponse(url="/app/team", status_code=303)


@router.post("/{member_id}/deactivate")
def team_deactivate(
    member_id: uuid.UUID,
    request: Request,
    user: Owner,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    member = db.get(User, member_id)
    if member is None or member.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Сотрудник не найден")
    if member.id == user.id:
        raise HTTPException(status_code=400, detail="Нельзя деактивировать себя")
    member.is_active = False
    db.execute(delete(UserSession).where(UserSession.user_id == member.id))
    db.commit()
    return RedirectResponse(url="/app/team", status_code=303)


@router.post("/{member_id}/delete")
def team_delete(
    member_id: uuid.UUID,
    request: Request,
    user: Owner,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    member = db.get(User, member_id)
    if member is None or member.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Сотрудник не найден")
    if member.id == user.id:
        raise HTTPException(status_code=400, detail="Нельзя удалить себя")
    inspections_count = db.scalar(
        select(func.count())
        .select_from(Inspection)
        .where(
            or_(
                Inspection.inspector_id == member.id,
                Inspection.assignee_id == member.id,
            )
        )
    )
    tasks_count = db.scalar(
        select(func.count()).select_from(Task).where(Task.assignee_id == member.id)
    )
    if inspections_count or tasks_count:
        message = quote(
            "У сотрудника есть проверки или задачи — удалить нельзя. "
            "Отключите сотрудника: доступ закроется, история сохранится."
        )
        return RedirectResponse(url=f"/app/team?error={message}", status_code=303)
    db.execute(delete(UserSession).where(UserSession.user_id == member.id))
    db.delete(member)
    db.commit()
    return RedirectResponse(url="/app/team", status_code=303)
