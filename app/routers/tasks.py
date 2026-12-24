import uuid
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_user
from app.enums import PhotoKind, TaskStatus, UserRole
from app.models import Inspection, InspectionItem, Photo, Point, Task, User
from app.permissions import can
from app.security import require_csrf
from app.services.events import track_event
from app.services.storage import MAX_UPLOAD_BYTES, StorageError, delete_file, save_image
from app.services.task_state import can_transition, is_overdue
from app.templating import render

router = APIRouter(prefix="/app/tasks")
CurrentUser = Annotated[User, Depends(require_user)]
Db = Annotated[Session, Depends(get_db)]


def _load_task(db: Session, user: User, task_id: uuid.UUID) -> Task:
    task = db.get(Task, task_id)
    if task is None or task.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    if user.role == UserRole.WORKER and task.assignee_id != user.id:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    return task


def _task_context(db: Session, user: User, task: Task, error: str | None = None) -> dict:
    point = db.get(Point, task.point_id)
    assignee = db.get(User, task.assignee_id)
    inspector = db.get(Inspection, task.inspection_id)
    item = db.get(InspectionItem, task.inspection_item_id)
    before_photo = db.get(Photo, task.before_photo_id) if task.before_photo_id else None
    after_photo = db.get(Photo, task.after_photo_id) if task.after_photo_id else None
    return {
        "task": task,
        "point": point,
        "assignee": assignee,
        "inspection": inspector,
        "item": item,
        "before_photo": before_photo,
        "after_photo": after_photo,
        "overdue": is_overdue(task.due_at, task.status),
        "can_work": can(
            user,
            "tasks.work",
            workspace_id=user.workspace_id,
            assignee_id=task.assignee_id,
        ),
        "can_reopen": can(user, "tasks.reopen", workspace_id=user.workspace_id),
        "error": error,
    }


@router.get("", response_class=HTMLResponse)
def tasks_list(request: Request, user: CurrentUser, db: Db):
    query = select(Task).where(Task.workspace_id == user.workspace_id)
    if user.role == UserRole.WORKER:
        query = query.where(Task.assignee_id == user.id)
    tasks = db.scalars(query.order_by(Task.created_at.desc())).all()
    point_rows = db.execute(
        select(Point.id, Point.name).where(Point.workspace_id == user.workspace_id)
    ).all()
    user_rows = db.execute(
        select(User.id, User.name).where(User.workspace_id == user.workspace_id)
    ).all()
    return render(
        request,
        "app/tasks.html",
        {
            "tasks": list(tasks),
            "point_names": dict(point_rows),
            "assignee_names": dict(user_rows),
            "overdue": {task.id for task in tasks if is_overdue(task.due_at, task.status)},
        },
    )


@router.get("/{task_id}", response_class=HTMLResponse)
def task_detail(task_id: uuid.UUID, request: Request, user: CurrentUser, db: Db):
    task = _load_task(db, user, task_id)
    context = _task_context(db, user, task, error=request.query_params.get("error"))
    return render(
        request,
        "app/task.html",
        context,
        status_code=400 if context["error"] else 200,
    )


@router.post("/{task_id}/start")
def task_start(
    task_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    task = _load_task(db, user, task_id)
    if not can(
        user, "tasks.work", workspace_id=user.workspace_id, assignee_id=task.assignee_id
    ):
        raise HTTPException(status_code=404, detail="Задача не найдена")
    if task.status == TaskStatus.IN_PROGRESS:
        return RedirectResponse(url=f"/app/tasks/{task.id}", status_code=303)
    if not can_transition(task.status, TaskStatus.IN_PROGRESS):
        message = "Закрытую задачу можно только вернуть в работу."
        return RedirectResponse(url=f"/app/tasks/{task.id}?error={quote(message)}", status_code=303)
    task.status = TaskStatus.IN_PROGRESS
    task.started_at = datetime.now(UTC)
    db.commit()
    return RedirectResponse(url=f"/app/tasks/{task.id}", status_code=303)


@router.post("/{task_id}/close")
async def task_close(
    task_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    db: Db,
    comment: str = Form(""),
    photo: UploadFile | None = None,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    task = _load_task(db, user, task_id)
    if not can(
        user, "tasks.work", workspace_id=user.workspace_id, assignee_id=task.assignee_id
    ):
        raise HTTPException(status_code=404, detail="Задача не найдена")
    has_file = bool(photo is not None and photo.filename)
    if not can_transition(task.status, TaskStatus.CLOSED, has_after_photo=has_file):
        message = (
            "Задача уже закрыта."
            if task.status == TaskStatus.CLOSED
            else "Прикрепите фото «после», чтобы закрыть задачу."
        )
        return RedirectResponse(url=f"/app/tasks/{task.id}?error={quote(message)}", status_code=303)

    data = await photo.read(MAX_UPLOAD_BYTES + 1)
    try:
        saved = save_image(data, user.workspace_id)
    except StorageError as exc:
        message = quote(str(exc))
        return RedirectResponse(url=f"/app/tasks/{task.id}?error={message}", status_code=303)

    after_photo = Photo(
        workspace_id=user.workspace_id,
        task_id=task.id,
        kind=PhotoKind.AFTER,
        storage_key=saved.storage_key,
        thumb_key=saved.thumb_key,
        mime=saved.mime,
        size=saved.size,
        width=saved.width,
        height=saved.height,
    )
    db.add(after_photo)
    db.flush()
    now = datetime.now(UTC)
    task.after_photo_id = after_photo.id
    task.status = TaskStatus.CLOSED
    task.closed_at = now
    task.closed_by = user.id
    task.close_comment = comment.strip()[:2000] or None
    if task.started_at is None:
        task.started_at = now
    track_event(
        db,
        "task_closed",
        workspace_id=user.workspace_id,
        user_id=user.id,
        meta={"task_id": str(task.id)},
    )
    db.commit()
    return RedirectResponse(url=f"/app/tasks/{task.id}", status_code=303)


@router.post("/{task_id}/delete")
def task_delete(
    task_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    if user.role != UserRole.OWNER:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    task = _load_task(db, user, task_id)
    photos = db.scalars(select(Photo).where(Photo.task_id == task.id)).all()
    storage_keys = [
        key for photo in photos for key in (photo.storage_key, photo.thumb_key) if key
    ]
    for photo in photos:
        db.delete(photo)
    db.flush()
    db.delete(task)
    db.commit()
    for key in storage_keys:
        delete_file(key)
    return RedirectResponse(url="/app/tasks", status_code=303)


@router.post("/{task_id}/reopen")
def task_reopen(
    task_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    task = _load_task(db, user, task_id)
    if not can(user, "tasks.reopen", workspace_id=user.workspace_id):
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    if not can_transition(task.status, TaskStatus.IN_PROGRESS):
        message = "Вернуть в работу можно только закрытую задачу."
        return RedirectResponse(url=f"/app/tasks/{task.id}?error={quote(message)}", status_code=303)
    task.status = TaskStatus.IN_PROGRESS
    task.reopen_count += 1
    task.closed_at = None
    task.closed_by = None
    db.commit()
    return RedirectResponse(url=f"/app/tasks/{task.id}", status_code=303)
