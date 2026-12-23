from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Lead
from app.schemas import LeadIn
from app.templating import templates

router = APIRouter()

UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
HIDDEN_KEYS = (*UTM_KEYS, "referrer")

FIELD_ERRORS = {
    "name": "Укажите имя",
    "company": "Укажите компанию",
    "contact": "Оставьте телефон, Telegram или email",
    "objects_count": "Выберите число объектов из списка",
    "comment": "Комментарий слишком длинный (до 2000 символов)",
    "consent": "Нужно согласие на обработку данных",
}


def _base_context() -> dict:
    return {"settings": get_settings()}


def _render_landing(
    request: Request,
    *,
    form: dict | None = None,
    errors: dict | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    if form is None:
        query = request.query_params
        form = {key: (query.get(key) or "")[:500] for key in HIDDEN_KEYS}
        form["objects_count"] = ""
        form["consent"] = False
        referer = request.headers.get("referer", "")
        if not form["referrer"] and referer:
            form["referrer"] = referer[:500]

    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={**_base_context(), "form": form, "errors": errors or {}},
        status_code=status_code,
    )


def _origin_allowed(request: Request) -> bool:
    """Публичная форма без CSRF-токена: отбиваем чужие Origin/Referer, если они есть."""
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


@router.get("/", response_class=HTMLResponse)
def landing(request: Request) -> HTMLResponse:
    return _render_landing(request)


@router.post("/lead")
def submit_lead(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    name: str = Form(""),
    company: str = Form(""),
    contact: str = Form(""),
    objects_count: str = Form(""),
    comment: str = Form(""),
    consent: str = Form(""),
    website: str = Form(""),
    referrer: str = Form(""),
    utm_source: str = Form(""),
    utm_medium: str = Form(""),
    utm_campaign: str = Form(""),
    utm_content: str = Form(""),
    utm_term: str = Form(""),
):
    raw = {
        "name": name[:500],
        "company": company[:500],
        "contact": contact[:500],
        "objects_count": objects_count[:100],
        "comment": comment[:5000],
        "consent": consent.strip().lower() in {"on", "1", "true", "yes"},
        "referrer": referrer[:1000],
        "utm_source": utm_source[:500],
        "utm_medium": utm_medium[:500],
        "utm_campaign": utm_campaign[:500],
        "utm_content": utm_content[:500],
        "utm_term": utm_term[:500],
    }

    if not _origin_allowed(request):
        return _render_landing(
            request,
            form=raw,
            errors={"form": "Не удалось отправить заявку. Обновите страницу и попробуйте ещё раз."},
            status_code=400,
        )

    # Honeypot: бот заполнил скрытое поле — делаем вид, что всё хорошо, но ничего не сохраняем.
    if website.strip():
        return RedirectResponse(url="/thanks", status_code=303)

    try:
        data = LeadIn(**raw)
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for error in exc.errors():
            field = str(error["loc"][0]) if error.get("loc") else ""
            errors.setdefault(field, FIELD_ERRORS.get(field, "Проверьте поле"))
        return _render_landing(request, form=raw, errors=errors, status_code=400)

    utm = {key: getattr(data, key) for key in UTM_KEYS if getattr(data, key)}
    if data.referrer:
        utm["referrer"] = data.referrer

    lead = Lead(
        name=data.name,
        company=data.company,
        contact=data.contact,
        objects_count=data.objects_count,
        comment=data.comment or None,
        utm=utm,
    )
    db.add(lead)
    db.commit()

    return RedirectResponse(url="/thanks", status_code=303)


@router.get("/thanks", response_class=HTMLResponse)
def thanks(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="thanks.html",
        context=_base_context(),
    )


@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="privacy.html",
        context=_base_context(),
    )


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    return "User-agent: *\nDisallow: /app/\nDisallow: /r/\n"
