import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException, Request

from app.config import get_settings

SESSION_COOKIE = "audit_session"
SESSION_TTL_DAYS = 30

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_valid(expected: str, provided: str) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided)


def require_csrf(request: Request, token: str = "") -> None:
    """CSRF для POST-форм кабинета: hidden-input или заголовок X-CSRF-Token (HTMX)."""
    session = getattr(request.state, "session", None)
    provided = token or request.headers.get("X-CSRF-Token", "")
    if session is None or not csrf_valid(session.csrf_token, provided):
        raise HTTPException(status_code=403, detail="Неверный CSRF-токен")


def is_origin_allowed(request: Request) -> bool:
    """Проверка Origin/Referer для публичных POST-форм без CSRF-сессии."""
    source = request.headers.get("origin") or request.headers.get("referer") or ""
    if not source:
        return True
    try:
        source_host = (urlsplit(source).hostname or "").lower()
    except ValueError:
        return False
    allowed = {
        (urlsplit(get_settings().app_url).hostname or "").lower(),
        (request.url.hostname or "").lower(),
    }
    allowed.discard("")
    return source_host in allowed
