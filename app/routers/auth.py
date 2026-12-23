from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import require_user
from app.enums import UserRole
from app.models import User, UserSession, Workspace
from app.schemas import LoginIn, RegisterIn
from app.security import (
    SESSION_COOKIE,
    SESSION_TTL_DAYS,
    csrf_valid,
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_token,
    is_origin_allowed,
    verify_password,
)
from app.services.events import track_event
from app.templating import render

router = APIRouter()

REGISTER_ERRORS = {
    "company": "Укажите название компании",
    "name": "Укажите имя",
    "email": "Укажите корректный email",
    "password": "Пароль — минимум 8 символов",
}


def _new_session(db: Session, user: User) -> tuple[str, UserSession]:
    token = generate_session_token()
    session = UserSession(
        token_hash=hash_token(token),
        user_id=user.id,
        csrf_token=generate_csrf_token(),
        expires_at=datetime.now(UTC) + timedelta(days=SESSION_TTL_DAYS),
    )
    db.add(session)
    return token, session


def _redirect_with_session(url: str, token: str) -> RedirectResponse:
    response = RedirectResponse(url=url, status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_https,
        path="/",
    )
    return response


def _render_register(request: Request, form: dict, errors: dict, status_code: int = 200):
    return render(
        request,
        "auth/register.html",
        {"form": form, "errors": errors},
        status_code=status_code,
    )


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request) -> HTMLResponse:
    form = {"company": "", "name": "", "email": ""}
    return _render_register(request, form, {})


@router.post("/register")
def register(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    company: str = Form(""),
    name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
):
    raw = {
        "company": company[:500],
        "name": name[:500],
        "email": email[:500],
        "password": password[:500],
    }
    if not is_origin_allowed(request):
        return _render_register(
            request,
            raw,
            {"form": "Не удалось создать аккаунт. Обновите страницу и попробуйте ещё раз."},
            status_code=400,
        )

    try:
        data = RegisterIn(**raw)
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for error in exc.errors():
            field = str(error["loc"][0]) if error.get("loc") else ""
            errors.setdefault(field, REGISTER_ERRORS.get(field, "Проверьте поле"))
        return _render_register(request, raw, errors, status_code=400)

    if db.scalar(select(User).where(User.email == data.email)) is not None:
        return _render_register(
            request,
            raw,
            {"email": "Пользователь с таким email уже зарегистрирован"},
            status_code=400,
        )

    # Регистрация в одной транзакции: workspace + owner + сессия + событие воронки.
    workspace = Workspace(name=data.company)
    db.add(workspace)
    db.flush()

    user = User(
        workspace_id=workspace.id,
        email=data.email,
        password_hash=hash_password(data.password),
        name=data.name,
        role=UserRole.OWNER,
    )
    db.add(user)
    db.flush()

    token, _ = _new_session(db, user)
    track_event(db, "user_registered", workspace_id=workspace.id, user_id=user.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _render_register(
            request,
            raw,
            {"email": "Пользователь с таким email уже зарегистрирован"},
            status_code=400,
        )

    return _redirect_with_session("/app", token)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    return render(
        request,
        "auth/login.html",
        {"form": {"email": ""}, "errors": {}, "demo_mode": get_settings().demo_mode},
    )


@router.post("/login")
def login(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    email: str = Form(""),
    password: str = Form(""),
):
    raw = {"email": email[:500]}

    def error_page(errors: dict) -> HTMLResponse:
        return render(
            request,
            "auth/login.html",
            {
                "form": raw,
                "errors": errors,
                "demo_mode": get_settings().demo_mode,
            },
            status_code=400,
        )

    if not is_origin_allowed(request):
        return error_page({"form": "Не удалось войти. Обновите страницу и попробуйте ещё раз."})

    try:
        data = LoginIn(email=email[:500], password=password[:500])
    except ValidationError:
        return error_page({"form": "Неверный email или пароль"})

    normalized_email = data.email.lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not user.is_active or not verify_password(user.password_hash, data.password):
        return error_page({"form": "Неверный email или пароль"})

    # Ротация сессии: старую cookie-сессию удаляем, выдаём новую.
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(old_token)))

    token, _ = _new_session(db, user)
    db.commit()
    return _redirect_with_session("/app", token)


@router.post("/logout")
def logout(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_user)],
    csrf_token: str = Form(""),
):
    session = request.state.session
    if not csrf_valid(session.csrf_token, csrf_token):
        raise HTTPException(status_code=403, detail="Неверный CSRF-токен")

    db.execute(delete(UserSession).where(UserSession.token_hash == session.token_hash))
    db.commit()

    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
