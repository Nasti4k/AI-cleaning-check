import re
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from app.db import get_db
from app.deps import require_roles
from app.enums import AiCheck, TemplateStatus
from app.models import Inspection, Template, TemplateItem, User
from app.security import require_csrf
from app.services import ai
from app.services.events import track_event
from app.services.storage import MAX_UPLOAD_BYTES
from app.templating import render

router = APIRouter(prefix="/app/templates")
OpsUser = Annotated[User, Depends(require_roles("owner"))]
Db = Annotated[Session, Depends(get_db)]

ITEM_KEY_RE = re.compile(r"^item-(\d+)-(id|zone|text|points|required_photo|ai_check)$")
ALLOWED_AI_CHECKS = {AiCheck.NONE, AiCheck.JOURNAL, AiCheck.EXPIRY}


def _get_template(db: Session, user: User, template_id: uuid.UUID) -> Template:
    template = db.get(Template, template_id)
    if template is None or template.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Шаблон не найден")
    return template


def _is_editable(db: Session, template: Template) -> bool:
    if template.status == TemplateStatus.DRAFT:
        return True
    used = db.scalar(
        select(func.count()).select_from(Inspection).where(Inspection.template_id == template.id)
    )
    return not used


def _row_from_item(index: int, item: TemplateItem | None = None) -> dict:
    if item is None:
        return {
            "index": index,
            "id": "",
            "zone": "",
            "text": "",
            "points": "1",
            "required_photo": False,
            "ai_check": AiCheck.NONE,
        }
    return {
        "index": index,
        "id": str(item.id),
        "zone": item.zone or "",
        "text": item.text,
        "points": str(item.points),
        "required_photo": bool(item.required_photo),
        "ai_check": item.ai_check or AiCheck.NONE,
    }


def _empty_row(index: int) -> dict:
    return _row_from_item(index, None)


def _journal_row() -> dict:
    return {
        "index": 0,
        "id": "",
        "zone": "Журнал",
        "text": "Журнал уборки",
        "points": "1",
        "required_photo": False,
        "ai_check": AiCheck.JOURNAL,
    }


def _ensure_journal_first(rows: list[dict]) -> list[dict]:
    """Гарантирует пункт журнала первым среди пунктов чек-листа."""
    journal_rows = [
        row for row in rows if row.get("ai_check") == AiCheck.JOURNAL and row.get("text")
    ]
    other_rows = [row for row in rows if row.get("ai_check") != AiCheck.JOURNAL]
    if not journal_rows:
        journal_rows = [_journal_row()]
    ordered = [*journal_rows, *other_rows]
    for index, row in enumerate(ordered):
        row["index"] = index
    return ordered


def _extract_rows(form: FormData) -> list[dict]:
    indices: set[int] = set()
    for key in form.keys():
        match = ITEM_KEY_RE.match(key)
        if match:
            indices.add(int(match.group(1)))
    rows = []
    for index in sorted(indices):
        raw_points = str(form.get(f"item-{index}-points", "1")).strip() or "1"
        ai_check = str(form.get(f"item-{index}-ai_check", AiCheck.NONE))
        rows.append(
            {
                "index": index,
                "id": str(form.get(f"item-{index}-id", "")).strip(),
                "zone": str(form.get(f"item-{index}-zone", "")).strip()[:120],
                "text": str(form.get(f"item-{index}-text", "")).strip()[:1000],
                "points": raw_points,
                "required_photo": f"item-{index}-required_photo" in form,
                "ai_check": ai_check if ai_check in ALLOWED_AI_CHECKS else AiCheck.NONE,
            }
        )
    return rows


def _validate_rows(rows: list[dict]) -> list[str]:
    errors: list[str] = []
    for row in rows:
        if not row["text"] and not row["id"]:
            continue
        if not row["text"]:
            continue
        try:
            points = int(row["points"])
        except ValueError:
            points = 0
        if not 1 <= points <= 10:
            errors.append("Баллы пункта — целое число от 1 до 10.")
    return errors


def _apply_rows(db: Session, template: Template, rows: list[dict]) -> None:
    existing = {item.id: item for item in template.items}
    keep_ids: set[uuid.UUID] = set()
    order_index = 0
    for row in rows:
        if not row["text"]:
            continue
        item = None
        if row["id"]:
            try:
                item = existing.get(uuid.UUID(row["id"]))
            except ValueError:
                item = None
        if item is None:
            item = TemplateItem(template_id=template.id)
            db.add(item)
        item.zone = row["zone"]
        item.text = row["text"]
        item.points = int(row["points"])
        item.required_photo = bool(row["required_photo"])
        item.critical = False
        item.ai_check = row["ai_check"]
        item.order_index = order_index
        order_index += 1
        if item.id is not None:
            keep_ids.add(item.id)
    for item in list(template.items):
        if item.id not in keep_ids:
            db.delete(item)


@router.get("", response_class=HTMLResponse)
def templates_list(request: Request, user: OpsUser, db: Db):
    templates = db.scalars(
        select(Template)
        .where(Template.workspace_id == user.workspace_id)
        .order_by(Template.created_at.desc())
    ).all()
    counts = {template.id: len(template.items) for template in templates}
    used_rows = db.execute(
        select(Inspection.template_id, func.count())
        .where(Inspection.workspace_id == user.workspace_id)
        .group_by(Inspection.template_id)
    ).all()
    used_counts = {template_id: count for template_id, count in used_rows}
    return render(
        request,
        "app/templates_list.html",
        {
            "templates": templates,
            "item_counts": counts,
            "used_counts": used_counts,
            "error": request.query_params.get("error"),
        },
        status_code=400 if request.query_params.get("error") else 200,
    )


@router.get("/new", response_class=HTMLResponse)
def template_new_page(request: Request, user: OpsUser):
    return render(
        request,
        "app/template_form.html",
        {
            "template": None,
            "rows": _ensure_journal_first([_empty_row(0)]),
            "errors": [],
            "form": {"title": "", "description": ""},
            "editable": True,
            "ai_description": "",
            "ai_message": None,
        },
    )


@router.post("")
async def template_create(
    request: Request,
    user: OpsUser,
    db: Db,
):
    form = await request.form()
    require_csrf(request, str(form.get("csrf_token", "")))
    title = str(form.get("title", "")).strip()[:255]
    description = str(form.get("description", "")).strip()[:5000]
    rows = _ensure_journal_first(_extract_rows(form))
    errors = _validate_rows(rows)
    if not title:
        errors.insert(0, "Укажите название шаблона.")
    if errors:
        return render(
            request,
            "app/template_form.html",
            {
                "template": None,
                "rows": rows,
                "errors": errors,
                "form": {"title": title, "description": description},
                "editable": True,
            },
            status_code=400,
        )

    template = Template(
        workspace_id=user.workspace_id,
        title=title,
        description=description,
        status=TemplateStatus.DRAFT,
        created_by=user.id,
    )
    db.add(template)
    db.flush()
    _apply_rows(db, template, rows)
    track_event(
        db,
        "template_created",
        workspace_id=user.workspace_id,
        user_id=user.id,
        meta={"template_id": str(template.id)},
    )
    db.commit()
    next_url = f"/app/templates/{template.id}/edit?saved=1"
    return RedirectResponse(url=next_url, status_code=303)


@router.post("/ai-draft", response_class=HTMLResponse)
async def template_ai_draft(
    request: Request,
    user: OpsUser,
    db: Db,
):
    form = await request.form()
    require_csrf(request, str(form.get("csrf_token", "")))
    description = str(form.get("ai_description", "")).strip()[:1000]

    journal = form.get("ai_journal")
    image_bytes: bytes | None = None
    mime = "image/jpeg"
    if journal is not None and getattr(journal, "filename", ""):
        data = await journal.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            return render(
                request,
                "app/template_form.html",
                {
                    "template": None,
                    "rows": _ensure_journal_first([_empty_row(0)]),
                    "errors": ["Фото журнала больше 15 МБ — выберите другое."],
                    "form": {"title": "", "description": ""},
                    "editable": True,
                    "ai_description": description,
                    "ai_message": None,
                },
                status_code=400,
            )
        if not data:
            return render(
                request,
                "app/template_form.html",
                {
                    "template": None,
                    "rows": _ensure_journal_first([_empty_row(0)]),
                    "errors": ["Файл журнала пустой — выберите другое фото."],
                    "form": {"title": "", "description": ""},
                    "editable": True,
                    "ai_description": description,
                    "ai_message": None,
                },
                status_code=400,
            )
        image_bytes = data
        mime = str(getattr(journal, "content_type", "") or "image/jpeg")

    if not description and image_bytes is None:
        return render(
            request,
            "app/template_form.html",
            {
                "template": None,
                "rows": _ensure_journal_first([_empty_row(0)]),
                "errors": ["Опишите объект или приложите фото журнала уборки."],
                "form": {"title": "", "description": ""},
                "editable": True,
                "ai_description": "",
                "ai_message": None,
            },
            status_code=400,
        )

    draft, used_fallback = await run_in_threadpool(
        lambda: ai.draft_template(
            db,
            workspace_id=user.workspace_id,
            description=description,
            image_bytes=image_bytes,
            mime=mime,
        )
    )
    rows = [
        {
            "index": index,
            "id": "",
            "zone": item.zone,
            "text": item.text,
            "points": str(item.points),
            "required_photo": item.required_photo,
            "ai_check": AiCheck.NONE,
        }
        for index, item in enumerate(draft.items)
    ]
    rows = _ensure_journal_first(rows)
    if used_fallback:
        message = "AI не ответил — показан базовый черновик, проверьте и поправьте пункты."
    elif image_bytes is not None:
        message = "AI распознал журнал и собрал черновик чек-листа по зонам — проверьте пункты."
    else:
        message = "AI-черновик готов — проверьте пункты и поправьте под объект."
    return render(
        request,
        "app/template_form.html",
        {
            "template": None,
            "rows": rows,
            "errors": [],
            "form": {"title": draft.title, "description": draft.description},
            "editable": True,
            "ai_description": description,
            "ai_message": message,
        },
    )


@router.get("/{template_id}/edit", response_class=HTMLResponse)
def template_edit_page(template_id: uuid.UUID, request: Request, user: OpsUser, db: Db):
    template = _get_template(db, user, template_id)
    editable = _is_editable(db, template)
    used = db.scalar(
        select(func.count()).select_from(Inspection).where(Inspection.template_id == template.id)
    )
    if editable:
        rows = [_row_from_item(index, item) for index, item in enumerate(template.items)]
        rows = _ensure_journal_first(rows)
    else:
        ordered_items = sorted(
            template.items,
            key=lambda item: (0 if item.ai_check == AiCheck.JOURNAL else 1, item.order_index),
        )
        rows = [_row_from_item(index, item) for index, item in enumerate(ordered_items)]
    rows.append(_empty_row(len(rows)))
    return render(
        request,
        "app/template_form.html",
        {
            "template": template,
            "rows": rows,
            "errors": [],
            "form": {"title": template.title, "description": template.description or ""},
            "editable": editable,
            "can_delete": not used,
            "saved": request.query_params.get("saved") == "1",
            "published": request.query_params.get("published") == "1",
            "error": request.query_params.get("error"),
        },
    )


@router.post("/{template_id}")
async def template_update(
    template_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
):
    template = _get_template(db, user, template_id)
    form = await request.form()
    require_csrf(request, str(form.get("csrf_token", "")))
    title = str(form.get("title", "")).strip()[:255]
    description = str(form.get("description", "")).strip()[:5000]
    rows = _ensure_journal_first(_extract_rows(form))
    errors = _validate_rows(rows)
    if not title:
        errors.insert(0, "Укажите название шаблона.")
    editable = _is_editable(db, template)
    if not editable:
        errors.append("Шаблон уже используется в проверках — редактирование недоступно.")
    if errors:
        return render(
            request,
            "app/template_form.html",
            {
                "template": template,
                "rows": rows,
                "errors": errors,
                "form": {"title": title, "description": description},
                "editable": editable,
            },
            status_code=400,
        )
    template.title = title
    template.description = description
    _apply_rows(db, template, rows)
    db.commit()
    return RedirectResponse(url=f"/app/templates/{template.id}/edit?saved=1", status_code=303)


@router.post("/{template_id}/delete")
async def template_delete(
    template_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
):
    template = _get_template(db, user, template_id)
    form = await request.form()
    require_csrf(request, str(form.get("csrf_token", "")))
    used = db.scalar(
        select(func.count()).select_from(Inspection).where(Inspection.template_id == template.id)
    )
    if used:
        message = quote(
            f"По шаблону есть проверки: {used}. "
            "Удалите их в разделе «Проверки» (включая черновики)."
        )
        return RedirectResponse(url=f"/app/templates?error={message}", status_code=303)
    db.delete(template)
    db.commit()
    return RedirectResponse(url="/app/templates", status_code=303)


@router.post("/{template_id}/publish")
async def template_publish(
    template_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
):
    template = _get_template(db, user, template_id)
    form = await request.form()
    require_csrf(request, str(form.get("csrf_token", "")))
    items = list(template.items)
    if not items:
        message = "Нельзя опубликовать шаблон без пунктов."
        return RedirectResponse(
            url=f"/app/templates/{template.id}/edit?error={quote(message)}", status_code=303
        )
    if any(item.points <= 0 for item in items):
        message = "У всех пунктов должно быть больше 0 баллов."
        return RedirectResponse(
            url=f"/app/templates/{template.id}/edit?error={quote(message)}", status_code=303
        )
    template.status = TemplateStatus.PUBLISHED
    db.commit()
    return RedirectResponse(
        url=f"/app/templates/{template.id}/edit?saved=1&published=1",
        status_code=303,
    )
