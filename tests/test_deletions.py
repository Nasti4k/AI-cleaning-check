import re
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.enums import InspectionStatus
from app.models import Inspection, InspectionItem, Photo, Point, Task, Template, User
from app.seed import seed_demo


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _login_owner(client: TestClient, db_session) -> User:
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    return owner


def test_owner_deletes_inspection_with_tasks_and_photos(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    _login_owner(client, db_session)
    inspection = db_session.scalar(
        select(Inspection).where(Inspection.status == InspectionStatus.SUBMITTED)
    )
    assert inspection is not None
    inspection_id = inspection.id
    item_ids = [item.id for item in inspection.items]
    task_ids = list(db_session.scalars(select(Task.id).where(Task.inspection_id == inspection_id)))

    page = client.get("/app/inspections")
    assert page.status_code == 200
    assert f'action="/app/inspections/{inspection_id}/delete"' in page.text
    response = client.post(
        f"/app/inspections/{inspection_id}/delete",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app/inspections"

    db_session.expire_all()
    assert db_session.get(Inspection, inspection_id) is None
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(InspectionItem)
            .where(InspectionItem.id.in_(item_ids))
        )
        == 0
    )
    assert (
        db_session.scalar(select(func.count()).select_from(Task).where(Task.id.in_(task_ids)))
        == 0
    )
    assert (
        db_session.scalar(
            select(func.count()).select_from(Photo).where(Photo.inspection_item_id.in_(item_ids))
        )
        == 0
    )


def test_owner_deletes_draft_inspection(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = _login_owner(client, db_session)
    point = db_session.scalar(select(Point).where(Point.workspace_id == owner.workspace_id))
    template = db_session.scalar(
        select(Template).where(
            Template.workspace_id == owner.workspace_id,
            Template.title == "Ежедневная уборка БЦ",
        )
    )
    worker = db_session.scalar(select(User).where(User.email == "worker@demo.local"))
    new_page = client.get("/app/inspections/new")
    created = client.post(
        "/app/inspections",
        data={
            "csrf_token": _csrf(new_page.text),
            "point_id": str(point.id),
            "template_id": str(template.id),
            "assignee_id": str(worker.id),
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"]
    inspection_id = location.rsplit("/", 1)[-1]

    checklist = client.get(location)
    assert checklist.status_code == 200
    assert f'action="/app/inspections/{inspection_id}/delete"' in checklist.text
    deleted = client.post(
        f"/app/inspections/{inspection_id}/delete",
        data={"csrf_token": _csrf(checklist.text)},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/app/inspections"
    db_session.expire_all()
    assert db_session.get(Inspection, uuid.UUID(inspection_id)) is None


def test_point_and_template_can_be_deleted_after_inspection(
    client: TestClient, db_session
):
    assert seed_demo(db_session) is True
    _login_owner(client, db_session)
    inspection = db_session.scalar(
        select(Inspection).where(Inspection.status == InspectionStatus.SUBMITTED)
    )
    point_id = inspection.point_id
    template_id = inspection.template_id

    points_page = client.get("/app/points")
    rejected_point = client.post(
        f"/app/points/{point_id}/delete",
        data={"csrf_token": _csrf(points_page.text)},
        follow_redirects=False,
    )
    assert rejected_point.status_code == 303
    assert "error=" in rejected_point.headers["location"]
    db_session.expire_all()
    assert db_session.get(Point, point_id) is not None

    templates_page = client.get("/app/templates")
    rejected_template = client.post(
        f"/app/templates/{template_id}/delete",
        data={"csrf_token": _csrf(templates_page.text)},
        follow_redirects=False,
    )
    assert rejected_template.status_code == 303
    assert "error=" in rejected_template.headers["location"]
    db_session.expire_all()
    assert db_session.get(Template, template_id) is not None

    inspections_page = client.get("/app/inspections")
    assert client.post(
        f"/app/inspections/{inspection.id}/delete",
        data={"csrf_token": _csrf(inspections_page.text)},
        follow_redirects=False,
    ).status_code == 303

    points_page = client.get("/app/points")
    assert f'action="/app/points/{point_id}/delete"' in points_page.text
    assert client.post(
        f"/app/points/{point_id}/delete",
        data={"csrf_token": _csrf(points_page.text)},
        follow_redirects=False,
    ).status_code == 303
    db_session.expire_all()
    assert db_session.get(Point, point_id) is None

    templates_page = client.get("/app/templates")
    assert client.post(
        f"/app/templates/{template_id}/delete",
        data={"csrf_token": _csrf(templates_page.text)},
        follow_redirects=False,
    ).status_code == 303
    db_session.expire_all()
    assert db_session.get(Template, template_id) is None


def test_worker_and_foreign_owner_cannot_delete_inspection(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    inspection = db_session.scalar(
        select(Inspection).where(Inspection.status == InspectionStatus.SUBMITTED)
    )
    inspection_id = inspection.id

    assert client.post(
        "/login",
        data={"email": "worker@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    tasks_page = client.get("/app/tasks")
    assert client.post(
        f"/app/inspections/{inspection_id}/delete",
        data={"csrf_token": _csrf(tasks_page.text)},
        follow_redirects=False,
    ).status_code == 403

    client.cookies.clear()
    assert client.post(
        "/register",
        data={
            "company": "Другая компания",
            "name": "Другой владелец",
            "email": "other@example.com",
            "password": "secret123",
        },
        follow_redirects=False,
    ).status_code == 303
    dashboard = client.get("/app")
    assert client.post(
        f"/app/inspections/{inspection_id}/delete",
        data={"csrf_token": _csrf(dashboard.text)},
        follow_redirects=False,
    ).status_code == 404
    db_session.expire_all()
    assert db_session.get(Inspection, inspection_id) is not None
