from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, UserSession
from app.security import SESSION_COOKIE, hash_token


class AuthRequired(Exception):
    """Нет активной сессии — редирект на /login (обрабатывается в main.py)."""


def get_optional_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None

    row = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == hash_token(token))
    ).first()
    if row is None:
        return None

    session, user = row
    if session.expires_at <= datetime.now(UTC) or not user.is_active:
        return None

    request.state.user = user
    request.state.session = session
    return user


def require_user(
    user: Annotated[User | None, Depends(get_optional_user)],
) -> User:
    if user is None:
        raise AuthRequired
    return user


def require_roles(*roles: str) -> Callable[..., User]:
    def dependency(user: Annotated[User, Depends(require_user)]) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="Недостаточно прав")
        return user

    return dependency
