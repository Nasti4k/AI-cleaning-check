import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.enums import InspectionStatus
from app.models import Inspection, InspectionItem, Lead, Photo, Point, Task, Template, User
from app.schemas import LeadIn
from app.security import is_origin_allowed
from app.services.events import track_event
from app.services.storage import StorageError, get_file
from app.services.task_state import is_overdue
from app.templating import render, templates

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

    if not is_origin_allowed(request):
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


def _public_inspection(db: Session, token: str) -> Inspection:
    inspection = db.scalar(select(Inspection).where(Inspection.public_token == token))
    if inspection is None or inspection.status != InspectionStatus.SUBMITTED:
        raise HTTPException(status_code=404, detail="Отчёт не найден")
    return inspection


def _photo_belongs_to_inspection(
    db: Session, inspection: Inspection, photo: Photo
) -> bool:
    if photo.workspace_id != inspection.workspace_id:
        return False
    if photo.inspection_item_id is not None:
        item = db.get(InspectionItem, photo.inspection_item_id)
        if item is not None and item.inspection_id == inspection.id:
            return True
    if photo.task_id is not None:
        task = db.get(Task, photo.task_id)
        if task is not None and task.inspection_id == inspection.id:
            return True
    return False


@router.get("/r/{token}", response_class=HTMLResponse)
def public_report(token: str, request: Request, db: Annotated[Session, Depends(get_db)]):
    inspection = _public_inspection(db, token)
    point = db.get(Point, inspection.point_id)
    template = db.get(Template, inspection.template_id)
    inspector = db.get(User, inspection.inspector_id)

    items = list(inspection.items)
    item_ids = [item.id for item in items]
    photos: dict[uuid.UUID, Photo] = {}
    if item_ids:
        for photo in db.scalars(
            select(Photo).where(Photo.inspection_item_id.in_(item_ids))
        ).all():
            photos[photo.inspection_item_id] = photo

    tasks = list(
        db.scalars(
            select(Task).where(Task.inspection_id == inspection.id).order_by(Task.created_at)
        ).all()
    )
    after_ids = [task.after_photo_id for task in tasks if task.after_photo_id is not None]
    task_photos: dict[uuid.UUID, Photo] = {}
    if after_ids:
        for photo in db.scalars(select(Photo).where(Photo.id.in_(after_ids))).all():
            task_photos[photo.id] = photo
    assignee_ids = {task.assignee_id for task in tasks}
    assignee_names = {
        user.id: user.name
        for user in db.scalars(select(User).where(User.id.in_(assignee_ids))).all()
    }
    now = datetime.now(UTC)
    context = {
        "inspection": inspection,
        "point": point,
        "template": template,
        "inspector": inspector,
        "items": items,
        "photos": photos,
        "critical_items": [item for item in items if item.critical],
        "tasks": tasks,
        "task_photos": task_photos,
        "assignee_names": assignee_names,
        "overdue": {
            task.id
            for task in tasks
            if is_overdue(task.due_at, task.status, now)
        },
        "report_url": f"/r/{inspection.public_token}",
    }

    track_event(
        db,
        "report_viewed",
        workspace_id=inspection.workspace_id,
        meta={"inspection_id": str(inspection.id)},
    )
    db.commit()

    response = render(request, "report.html", context)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@router.get("/r/{token}/photos/{photo_id}")
def public_report_photo(
    token: str,
    photo_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    inspection = _public_inspection(db, token)
    photo = db.get(Photo, photo_id)
    if photo is None or not _photo_belongs_to_inspection(db, inspection, photo):
        raise HTTPException(status_code=404, detail="Фото не найдено")
    try:
        content = get_file(photo.storage_key)
    except StorageError as exc:
        raise HTTPException(status_code=404, detail="Фото не найдено") from exc
    return Response(
        content=content,
        media_type=photo.mime or "image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )
