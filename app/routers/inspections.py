import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import get_db
from app.deps import require_roles
from app.enums import AiCheck, InspectionStatus, PhotoKind, TaskStatus, TemplateStatus, UserRole
from app.models import Inspection, InspectionItem, Photo, Point, Task, Template, User
from app.security import require_csrf
from app.services import ai
from app.services.events import track_event
from app.services.ocr_parsers import employee_matches, plan_journal_fill, today_msk
from app.services.scoring import calculate_score
from app.services.storage import (
    MAX_UPLOAD_BYTES,
    StorageError,
    delete_file,
    get_file,
    save_image,
)
from app.templating import render

router = APIRouter(prefix="/app/inspections")
OpsUser = Annotated[User, Depends(require_roles("owner"))]
Db = Annotated[Session, Depends(get_db)]


def _get_inspection(db: Session, user: User, inspection_id: uuid.UUID) -> Inspection:
    inspection = db.get(Inspection, inspection_id)
    if inspection is None or inspection.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Проверка не найдена")
    return inspection


def _get_item(inspection: Inspection, item_id: uuid.UUID) -> InspectionItem:
    for item in inspection.items:
        if item.id == item_id:
            return item
    raise HTTPException(status_code=404, detail="Пункт проверки не найден")


def _photos_by_item(db: Session, inspection: Inspection) -> dict[uuid.UUID, Photo]:
    item_ids = [item.id for item in inspection.items]
    if not item_ids:
        return {}
    photos = db.scalars(select(Photo).where(Photo.inspection_item_id.in_(item_ids))).all()
    return {photo.inspection_item_id: photo for photo in photos}


def _ordered_items(items: list[InspectionItem]) -> list[InspectionItem]:
    return sorted(
        items,
        key=lambda item: (0 if item.ai_check == AiCheck.JOURNAL else 1, item.order_index),
    )


def _clear_journal_ai_result(item: InspectionItem) -> None:
    item.ai_data = None
    item.ai_confirmed = False
    item.answer_bool = None
    item.passed = None
    item.comment = None


def _clear_auto_filled_items(inspection: Inspection) -> None:
    for regular in inspection.items:
        if regular.ai_check == AiCheck.JOURNAL:
            continue
        if regular.ai_confirmed:
            regular.answer_bool = None
            regular.passed = None
            regular.comment = None
            regular.ai_data = None
            regular.ai_confirmed = False


def _apply_journal_records(
    db: Session,
    user: User,
    inspection: Inspection,
    item: InspectionItem,
    records: list[dict],
    *,
    track: bool = True,
) -> None:
    regular_items = [i for i in inspection.items if i.ai_check != AiCheck.JOURNAL]
    _clear_auto_filled_items(inspection)
    planned = plan_journal_fill(
        records,
        regular_items,
        inspection_date=inspection.inspection_date,
        days=inspection.period_days,
    )
    evaluated = planned["evaluation"]
    by_id = {regular.id: regular for regular in regular_items}
    for row in planned["items"]:
        target = by_id.get(row["item_id"])
        if target is None:
            continue
        target.answer_bool = row["passed"]
        target.passed = row["passed"]
        target.comment = row["comment"]
        target.ai_data = {
            "source": "journal",
            "employee": row.get("employee") or "",
            "date": row.get("date") or "",
        }
        target.ai_confirmed = True

    missing = list(evaluated.get("missing_dates") or [])
    journal_ok = len(missing) == 0
    item.ai_data = evaluated
    item.ai_confirmed = True
    item.answer_bool = journal_ok
    item.passed = journal_ok
    if missing:
        item.comment = ("Пропуски: " + ", ".join(missing))[:2000]
    else:
        item.comment = (
            f"Заполнено по журналу: {evaluated['filled_passed']} из {evaluated['filled_total']}"
        )
    if track:
        track_event(
            db,
            "ocr_applied",
            workspace_id=user.workspace_id,
            user_id=user.id,
            meta={
                "inspection_id": str(item.inspection_id),
                "item_id": str(item.id),
                "missing_count": len(missing),
                "filled_passed": evaluated["filled_passed"],
                "filled_total": evaluated["filled_total"],
            },
        )
    db.commit()


def _recognize_and_apply_journal(
    db: Session,
    user: User,
    inspection: Inspection,
    item: InspectionItem,
) -> None:
    """Распознаёт журнал и заполняет обычные пункты чек-листа по записям."""
    item.answer_bool = None
    item.passed = None
    item.ai_confirmed = False
    item.comment = None
    _clear_auto_filled_items(inspection)

    photo = db.scalar(select(Photo).where(Photo.inspection_item_id == item.id))
    if photo is None:
        item.ai_data = {"error": "Сначала загрузите фото журнала."}
        item.ai_confirmed = False
        db.commit()
        return
    try:
        image_bytes = get_file(photo.storage_key)
    except StorageError:
        item.ai_data = {"error": "Фото не найдено — загрузите его заново."}
        item.ai_confirmed = False
        db.commit()
        return

    try:
        records = ai.recognize_journal(
            db,
            workspace_id=user.workspace_id,
            image_bytes=image_bytes,
            mime=photo.mime,
        )
    except ai.AiError as exc:
        item.ai_data = {"error": exc.message}
        item.ai_confirmed = False
        db.commit()
        return

    _apply_journal_records(db, user, inspection, item, records)


def _inspection_context(
    db: Session,
    user: User,
    inspection: Inspection,
    *,
    errors: list[str] | None = None,
    error: str | None = None,
    error_item_id: str | None = None,
) -> dict:
    photos = _photos_by_item(db, inspection)
    point = db.get(Point, inspection.point_id)
    template = db.get(Template, inspection.template_id)
    assignee = db.get(User, inspection.assignee_id)
    items = _ordered_items(list(inspection.items))
    regular_items = [item for item in items if item.ai_check != AiCheck.JOURNAL]
    return {
        "inspection": inspection,
        "items": items,
        "items_total": len(regular_items),
        "photos": photos,
        "point": point,
        "template": template,
        "assignee": assignee,
        "answered_count": sum(1 for item in regular_items if item.answer_bool is not None),
        "errors": errors or [],
        "error": error,
        "error_item_id": error_item_id,
    }


@router.get("", response_class=HTMLResponse)
def inspections_list(request: Request, user: OpsUser, db: Db):
    submitted = db.scalars(
        select(Inspection)
        .where(
            Inspection.workspace_id == user.workspace_id,
            Inspection.status == InspectionStatus.SUBMITTED,
        )
        .order_by(Inspection.completed_at.desc())
    ).all()
    drafts = db.scalars(
        select(Inspection)
        .where(
            Inspection.workspace_id == user.workspace_id,
            Inspection.status == InspectionStatus.DRAFT,
        )
        .order_by(Inspection.started_at.desc())
    ).all()
    all_inspections = [*submitted, *drafts]
    point_ids = {inspection.point_id for inspection in all_inspections}
    template_ids = {inspection.template_id for inspection in all_inspections}
    inspector_ids = {inspection.inspector_id for inspection in all_inspections}
    point_names = {
        point.id: point.name
        for point in db.scalars(select(Point).where(Point.id.in_(point_ids))).all()
    }
    template_names = {
        template.id: template.title
        for template in db.scalars(select(Template).where(Template.id.in_(template_ids))).all()
    }
    inspector_names = {
        inspector.id: inspector.name
        for inspector in db.scalars(select(User).where(User.id.in_(inspector_ids))).all()
    }
    return render(
        request,
        "app/inspections.html",
        {
            "inspections": list(submitted),
            "drafts": list(drafts),
            "point_names": point_names,
            "template_names": template_names,
            "inspector_names": inspector_names,
        },
    )


@router.get("/new", response_class=HTMLResponse)
def inspection_new_page(request: Request, user: OpsUser, db: Db):
    points = db.scalars(
        select(Point).where(Point.workspace_id == user.workspace_id).order_by(Point.name)
    ).all()
    templates = db.scalars(
        select(Template)
        .where(
            Template.workspace_id == user.workspace_id,
            Template.status == TemplateStatus.PUBLISHED,
        )
        .order_by(Template.title)
    ).all()
    workers = db.scalars(
        select(User)
        .where(
            User.workspace_id == user.workspace_id,
            User.role == UserRole.WORKER,
            User.is_active.is_(True),
        )
        .order_by(User.name)
    ).all()
    return render(
        request,
        "app/inspection_new.html",
        {
            "points": points,
            "templates": templates,
            "workers": workers,
            "selected_point_id": request.query_params.get("point_id", ""),
            "today": today_msk().isoformat(),
            "period_days": request.query_params.get("period_days") or "7",
            "error": request.query_params.get("error"),
        },
    )


@router.post("")
def inspection_create(
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
    point_id: str = Form(""),
    template_id: str = Form(""),
    assignee_id: str = Form(""),
    inspection_date: str = Form(""),
    period_days: str = Form(""),
):
    require_csrf(request, csrf_token)
    try:
        point_uuid = uuid.UUID(point_id)
        template_uuid = uuid.UUID(template_id)
        assignee_uuid = uuid.UUID(assignee_id)
    except ValueError:
        message = quote("Выберите объект, шаблон и исполнителя")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)
    try:
        parsed_date = date.fromisoformat(inspection_date) if inspection_date else today_msk()
    except ValueError:
        message = quote("Укажите корректную дату проверки")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)
    if parsed_date > today_msk():
        message = quote("Дата проверки не может быть в будущем")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)
    try:
        parsed_period = int((period_days or "7").strip())
    except ValueError:
        parsed_period = 0
    if not 1 <= parsed_period <= 365:
        message = quote("Период проверки — целое число от 1 до 365 дней")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)

    point = db.get(Point, point_uuid)
    if point is None or point.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Объект не найден")
    template = db.get(Template, template_uuid)
    if template is None or template.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Шаблон не найден")
    if template.status != TemplateStatus.PUBLISHED:
        message = quote("Выберите опубликованный шаблон")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)
    assignee = db.get(User, assignee_uuid)
    if (
        assignee is None
        or assignee.workspace_id != user.workspace_id
        or assignee.role != UserRole.WORKER
        or not assignee.is_active
    ):
        message = quote("Добавьте исполнителя в разделе Команда")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)
    if not template.items:
        message = quote("В шаблоне нет пунктов")
        return RedirectResponse(url=f"/app/inspections/new?error={message}", status_code=303)

    inspection = Inspection(
        workspace_id=user.workspace_id,
        point_id=point.id,
        template_id=template.id,
        inspector_id=user.id,
        assignee_id=assignee.id,
        status=InspectionStatus.DRAFT,
        public_token=secrets.token_urlsafe(16),
        inspection_date=parsed_date,
        period_days=parsed_period,
    )
    db.add(inspection)
    db.flush()
    ordered_template_items = sorted(
        template.items,
        key=lambda item: (0 if item.ai_check == AiCheck.JOURNAL else 1, item.order_index),
    )
    for index, template_item in enumerate(ordered_template_items):
        db.add(
            InspectionItem(
                inspection_id=inspection.id,
                template_item_id=template_item.id,
                zone=template_item.zone,
                text=template_item.text,
                points=template_item.points,
                required_photo=template_item.required_photo,
                critical=False,
                ai_check=template_item.ai_check,
                order_index=index,
            )
        )
    db.commit()
    return RedirectResponse(url=f"/app/inspections/{inspection.id}", status_code=303)


@router.get("/{inspection_id}", response_class=HTMLResponse)
def inspection_page(inspection_id: uuid.UUID, request: Request, user: OpsUser, db: Db):
    inspection = _get_inspection(db, user, inspection_id)
    if inspection.status == InspectionStatus.SUBMITTED:
        return RedirectResponse(url=f"/app/inspections/{inspection.id}/result", status_code=303)
    context = _inspection_context(db, user, inspection, error=request.query_params.get("error"))
    return render(
        request,
        "app/inspection.html",
        context,
        status_code=400 if context["error"] else 200,
    )


@router.post("/{inspection_id}/items/{item_id}")
async def inspection_item_update(
    inspection_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    answer: str = Form(""),
    comment: str = Form(""),
    recognize: str = Form(""),
    photo: UploadFile | None = None,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    inspection = _get_inspection(db, user, inspection_id)
    if inspection.status != InspectionStatus.DRAFT:
        return RedirectResponse(url=f"/app/inspections/{inspection.id}/result", status_code=303)
    item = _get_item(inspection, item_id)
    back_url = f"/app/inspections/{inspection.id}#item-{item.id}"
    recognize_requested = recognize.strip().lower() in {"1", "true", "yes", "on"}

    journal_uploaded = False
    if photo is not None and photo.filename:
        data = await photo.read(MAX_UPLOAD_BYTES + 1)
        try:
            saved = save_image(data, user.workspace_id)
        except StorageError as exc:
            return RedirectResponse(
                url=f"/app/inspections/{inspection.id}?error={quote(str(exc))}#item-{item.id}",
                status_code=303,
            )
        existing = db.scalar(select(Photo).where(Photo.inspection_item_id == item.id))
        if existing is not None:
            db.delete(existing)
            db.flush()
        db.add(
            Photo(
                workspace_id=user.workspace_id,
                inspection_item_id=item.id,
                kind=PhotoKind.EVIDENCE,
                storage_key=saved.storage_key,
                thumb_key=saved.thumb_key,
                mime=saved.mime,
                size=saved.size,
                width=saved.width,
                height=saved.height,
            )
        )
        db.flush()
        if item.ai_check == AiCheck.JOURNAL:
            _clear_journal_ai_result(item)
            journal_uploaded = True

    if answer in ("yes", "no"):
        new_answer = answer == "yes"
        if item.ai_confirmed and item.answer_bool != new_answer:
            item.ai_confirmed = False
        item.answer_bool = new_answer
        item.passed = new_answer
    if item.ai_check != AiCheck.JOURNAL:
        item.comment = comment.strip()[:2000] or None
    elif comment.strip():
        item.comment = comment.strip()[:2000]
    if item.ai_check == AiCheck.JOURNAL and (journal_uploaded or recognize_requested):
        has_photo = db.scalar(select(Photo).where(Photo.inspection_item_id == item.id))
        if has_photo is None:
            message = "Сначала загрузите фото журнала."
            return RedirectResponse(
                url=f"/app/inspections/{inspection.id}?error={quote(message)}#item-{item.id}",
                status_code=303,
            )
        await run_in_threadpool(_recognize_and_apply_journal, db, user, inspection, item)
    else:
        db.commit()
    return RedirectResponse(url=back_url, status_code=303)


@router.post("/{inspection_id}/items/{item_id}/ai")
async def inspection_item_ai(
    inspection_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    inspection = _get_inspection(db, user, inspection_id)
    if inspection.status != InspectionStatus.DRAFT:
        return RedirectResponse(url=f"/app/inspections/{inspection.id}/result", status_code=303)
    item = _get_item(inspection, item_id)
    back_url = f"/app/inspections/{inspection.id}#item-{item.id}"
    if item.ai_check != AiCheck.JOURNAL:
        return RedirectResponse(url=back_url, status_code=303)

    photo = db.scalar(select(Photo).where(Photo.inspection_item_id == item.id))
    if photo is None:
        message = "Сначала загрузите фото журнала."
        return RedirectResponse(
            url=f"/app/inspections/{inspection.id}?error={quote(message)}#item-{item.id}",
            status_code=303,
        )
    await run_in_threadpool(_recognize_and_apply_journal, db, user, inspection, item)
    return RedirectResponse(url=back_url, status_code=303)


@router.post("/{inspection_id}/submit")
def inspection_submit(
    inspection_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    inspection = _get_inspection(db, user, inspection_id)
    if inspection.status != InspectionStatus.DRAFT:
        return RedirectResponse(url=f"/app/inspections/{inspection.id}/result", status_code=303)

    items = _ordered_items(list(inspection.items))
    regular_items = [item for item in items if item.ai_check != AiCheck.JOURNAL]
    photos = _photos_by_item(db, inspection)
    errors: list[str] = []
    error_item_id: str | None = None
    for item in regular_items:
        item_errors: list[str] = []
        if item.required_photo and item.id not in photos:
            item_errors.append(f"Нужно фото: {item.text}")
        if item.answer_bool is None:
            item_errors.append(f"Выберите «Да» или «Нет»: {item.text}")
        if item_errors and error_item_id is None:
            error_item_id = str(item.id)
        errors.extend(item_errors)
    if errors:
        context = _inspection_context(
            db,
            user,
            inspection,
            errors=errors,
            error_item_id=error_item_id,
        )
        return render(request, "app/inspection.html", context, status_code=400)

    for item in regular_items:
        item.passed = item.answer_bool is True
    score = calculate_score(items)
    now = datetime.now(UTC)
    inspection.earned_points = score.earned_points
    inspection.max_points = score.max_points
    inspection.score_percent = score.score_percent
    inspection.critical_failed = False
    inspection.passed = score.passed
    inspection.status = InspectionStatus.SUBMITTED
    inspection.completed_at = now

    point = db.get(Point, inspection.point_id)
    point_name = point.name if point else ""
    workers = db.scalars(
        select(User).where(
            User.workspace_id == inspection.workspace_id,
            User.role == UserRole.WORKER,
            User.is_active.is_(True),
        )
    ).all()
    failed_items = [
        item
        for item in items
        if (item.ai_check == AiCheck.JOURNAL and item.answer_bool is False)
        or (item.ai_check != AiCheck.JOURNAL and not item.passed)
    ]
    for item in failed_items:
        before_photo = photos.get(item.id)
        task_assignee_id = inspection.assignee_id
        journal_employee = ""
        if isinstance(item.ai_data, dict):
            journal_employee = str(item.ai_data.get("employee") or "")
        if journal_employee:
            matched = next(
                (worker for worker in workers if employee_matches(journal_employee, worker.name)),
                None,
            )
            if matched is not None:
                task_assignee_id = matched.id
        description_parts = [
            f"Зона: {item.zone or '—'}",
            f"Объект: {point_name}",
            f"Комментарий: {item.comment or '—'}",
            f"Проверка: /app/inspections/{inspection.id}",
        ]
        task = Task(
            workspace_id=inspection.workspace_id,
            inspection_id=inspection.id,
            inspection_item_id=item.id,
            point_id=inspection.point_id,
            title=f"Устранить: {item.text}"[:300],
            description="\n".join(description_parts),
            assignee_id=task_assignee_id,
            due_at=now + timedelta(hours=24),
            status=TaskStatus.OPEN,
            before_photo_id=before_photo.id if before_photo else None,
        )
        db.add(task)
        db.flush()
        track_event(
            db,
            "task_created",
            workspace_id=inspection.workspace_id,
            user_id=user.id,
            meta={"task_id": str(task.id), "inspection_id": str(inspection.id)},
        )
    track_event(
        db,
        "inspection_completed",
        workspace_id=inspection.workspace_id,
        user_id=user.id,
        meta={
            "inspection_id": str(inspection.id),
            "score_percent": score.score_percent,
            "passed": score.passed,
        },
    )
    db.commit()
    return RedirectResponse(url=f"/app/inspections/{inspection.id}/result", status_code=303)


@router.post("/{inspection_id}/delete")
def inspection_delete(
    inspection_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    inspection = _get_inspection(db, user, inspection_id)
    task_ids = list(db.scalars(select(Task.id).where(Task.inspection_id == inspection.id)).all())
    item_ids = list(
        db.scalars(
            select(InspectionItem.id).where(InspectionItem.inspection_id == inspection.id)
        ).all()
    )
    conditions = []
    if item_ids:
        conditions.append(Photo.inspection_item_id.in_(item_ids))
    if task_ids:
        conditions.append(Photo.task_id.in_(task_ids))
    photos = db.scalars(select(Photo).where(or_(*conditions))).all() if conditions else []
    storage_keys = [key for photo in photos for key in (photo.storage_key, photo.thumb_key) if key]
    for photo in photos:
        db.delete(photo)
    db.flush()
    if task_ids:
        db.execute(delete(Task).where(Task.inspection_id == inspection.id))
        db.flush()
    db.delete(inspection)
    db.commit()
    for key in storage_keys:
        delete_file(key)
    return RedirectResponse(url="/app/inspections", status_code=303)


@router.get("/{inspection_id}/result", response_class=HTMLResponse)
def inspection_result(inspection_id: uuid.UUID, request: Request, user: OpsUser, db: Db):
    inspection = _get_inspection(db, user, inspection_id)
    if inspection.status == InspectionStatus.DRAFT:
        return RedirectResponse(url=f"/app/inspections/{inspection.id}", status_code=303)
    context = _inspection_context(db, user, inspection)
    tasks = db.scalars(
        select(Task).where(Task.inspection_id == inspection.id).order_by(Task.created_at)
    ).all()
    context["tasks"] = list(tasks)
    point = context["point"]
    context["point_names"] = {inspection.point_id: point.name if point else ""}
    return render(request, "app/inspection_result.html", context)
