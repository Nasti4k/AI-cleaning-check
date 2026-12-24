import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_roles
from app.models import Inspection, Point, User
from app.security import require_csrf
from app.templating import render

router = APIRouter(prefix="/app/points")
OpsUser = Annotated[User, Depends(require_roles("owner"))]
Db = Annotated[Session, Depends(get_db)]


def _get_point(db: Session, user: User, point_id: uuid.UUID) -> Point:
    point = db.get(Point, point_id)
    if point is None or point.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Объект не найден")
    return point


@router.get("", response_class=HTMLResponse)
def points_list(request: Request, user: OpsUser, db: Db):
    points = db.scalars(
        select(Point).where(Point.workspace_id == user.workspace_id).order_by(Point.name)
    ).all()
    counts_rows = db.execute(
        select(Inspection.point_id, func.count())
        .where(Inspection.workspace_id == user.workspace_id)
        .group_by(Inspection.point_id)
    ).all()
    inspection_counts = {point_id: count for point_id, count in counts_rows}
    return render(
        request,
        "app/points.html",
        {
            "points": points,
            "inspection_counts": inspection_counts,
            "error": request.query_params.get("error"),
        },
        status_code=400 if request.query_params.get("error") else 200,
    )


@router.post("")
def point_create(
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
    name: str = Form(""),
    address: str = Form(""),
    client_name: str = Form(""),
):
    require_csrf(request, csrf_token)
    name = name.strip()[:200]
    if not name:
        message = quote("Укажите название объекта")
        return RedirectResponse(url=f"/app/points?error={message}", status_code=303)
    db.add(
        Point(
            workspace_id=user.workspace_id,
            name=name,
            address=address.strip()[:300],
            client_name=client_name.strip()[:200],
        )
    )
    db.commit()
    return RedirectResponse(url="/app/points", status_code=303)


@router.get("/{point_id}/edit", response_class=HTMLResponse)
def point_edit_page(point_id: uuid.UUID, request: Request, user: OpsUser, db: Db):
    point = _get_point(db, user, point_id)
    return render(request, "app/point_edit.html", {"point": point})


@router.post("/{point_id}")
def point_update(
    point_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
    name: str = Form(""),
    address: str = Form(""),
    client_name: str = Form(""),
):
    require_csrf(request, csrf_token)
    point = _get_point(db, user, point_id)
    name = name.strip()[:200]
    if not name:
        point.name = point.name
        return render(
            request,
            "app/point_edit.html",
            {"point": point, "error": "Укажите название объекта"},
            status_code=400,
        )
    point.name = name
    point.address = address.strip()[:300]
    point.client_name = client_name.strip()[:200]
    db.commit()
    return RedirectResponse(url="/app/points", status_code=303)


@router.post("/{point_id}/delete")
def point_delete(
    point_id: uuid.UUID,
    request: Request,
    user: OpsUser,
    db: Db,
    csrf_token: str = Form(""),
):
    require_csrf(request, csrf_token)
    point = _get_point(db, user, point_id)
    used = db.scalar(
        select(func.count()).select_from(Inspection).where(Inspection.point_id == point.id)
    )
    if used:
        message = quote(
            f"По объекту есть проверки: {used}. "
            "Удалите их в разделе «Проверки» (включая черновики)."
        )
        return RedirectResponse(url=f"/app/points?error={message}", status_code=303)
    db.delete(point)
    db.commit()
    return RedirectResponse(url="/app/points", status_code=303)
