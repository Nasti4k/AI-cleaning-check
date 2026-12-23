import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_user
from app.enums import UserRole
from app.models import Inspection, InspectionItem, Photo, Task, User
from app.services.storage import StorageError, get_file

router = APIRouter(prefix="/app/photos")
CurrentUser = Annotated[User, Depends(require_user)]
Db = Annotated[Session, Depends(get_db)]


@router.get("/{photo_id}")
def photo_file(photo_id: uuid.UUID, request: Request, user: CurrentUser, db: Db) -> Response:
    photo = db.get(Photo, photo_id)
    if photo is None or photo.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Фото не найдено")

    if user.role == UserRole.WORKER:
        allowed = False
        if photo.task_id is not None:
            task = db.get(Task, photo.task_id)
            allowed = task is not None and task.assignee_id == user.id
        elif photo.inspection_item_id is not None:
            item = db.get(InspectionItem, photo.inspection_item_id)
            inspection = db.get(Inspection, item.inspection_id) if item else None
            allowed = inspection is not None and inspection.assignee_id == user.id
        if not allowed:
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
