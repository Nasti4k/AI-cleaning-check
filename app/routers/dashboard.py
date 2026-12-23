from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_user
from app.enums import InspectionStatus, TaskStatus, UserRole
from app.models import Inspection, Point, Task, User
from app.services.scoring import score_dynamics
from app.services.task_state import is_overdue
from app.templating import render

router = APIRouter(prefix="/app")


@router.get("", response_class=HTMLResponse)
def dashboard(
    request: Request,
    user: Annotated[User, Depends(require_user)],
    db: Annotated[Session, Depends(get_db)],
):
    if user.role == UserRole.WORKER:
        return RedirectResponse(url="/app/tasks", status_code=303)

    points = db.scalars(
        select(Point).where(Point.workspace_id == user.workspace_id).order_by(Point.name)
    ).all()
    now = datetime.now(UTC)
    rows = []
    for point in points:
        inspections = db.scalars(
            select(Inspection)
            .where(
                Inspection.workspace_id == user.workspace_id,
                Inspection.point_id == point.id,
                Inspection.status == InspectionStatus.SUBMITTED,
            )
            .order_by(Inspection.completed_at.desc())
        ).all()
        latest = inspections[0] if inspections else None
        previous = inspections[1] if len(inspections) > 1 else None
        open_tasks = db.scalars(
            select(Task).where(
                Task.workspace_id == user.workspace_id,
                Task.point_id == point.id,
                Task.status != TaskStatus.CLOSED,
            )
        ).all()
        rows.append(
            {
                "point": point,
                "latest": latest,
                "dynamics": score_dynamics(
                    previous.score_percent if previous else None,
                    latest.score_percent if latest else None,
                ),
                "open_count": len(open_tasks),
                "overdue_count": sum(
                    1 for task in open_tasks if is_overdue(task.due_at, task.status, now)
                ),
            }
        )
    return render(request, "app/dashboard.html", {"rows": rows})
