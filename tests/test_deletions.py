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


def test_owner_deletes_task_and_after_photo(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    _login_owner(client, db_session)
    task = db_session.scalar(
        select(Task).where(Task.status == "closed", Task.after_photo_id.is_not(None))
    )
    assert task is not None
    task_id = task.id
    before_photo_id = task.before_photo_id
    after_photo_id = task.after_photo_id
    assert before_photo_id is not None and after_photo_id is not None

    tasks_page = client.get("/app/tasks")
    assert tasks_page.status_code == 200
    assert f'action="/app/tasks/{task_id}/delete"' in tasks_page.text
    detail = client.get(f"/app/tasks/{task_id}")
    assert f'action="/app/tasks/{task_id}/delete"' in detail.text

    response = client.post(
        f"/app/tasks/{task_id}/delete",
        data={"csrf_token": _csrf(tasks_page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app/tasks"
    db_session.expire_all()
    assert db_session.get(Task, task_id) is None
    assert db_session.get(Photo, after_photo_id) is None
    assert db_session.get(Photo, before_photo_id) is not None


def test_worker_cannot_delete_task(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    task = db_session.scalar(select(Task))
    assert client.post(
        "/login",
        data={"email": "worker@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    tasks_page = client.get("/app/tasks")
    assert f'action="/app/tasks/{task.id}/delete"' not in tasks_page.text
    response = client.post(
        f"/app/tasks/{task.id}/delete",
        data={"csrf_token": _csrf(tasks_page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 403
    db_session.expire_all()
    assert db_session.get(Task, task.id) is not None


def test_owner_adds_and_deletes_team_member(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = _login_owner(client, db_session)
    team_page = client.get("/app/team")
    assert team_page.status_code == 200
    added = client.post(
        "/app/team",
        data={
            "csrf_token": _csrf(team_page.text),
            "name": "Новый сотрудник",
            "email": "new-worker@example.com",
            "password": "secret123",
        },
        follow_redirects=False,
    )
    assert added.status_code == 303
    db_session.expire_all()
    member = db_session.scalar(select(User).where(User.email == "new-worker@example.com"))
    assert member is not None
    member_id = member.id

    team_page = client.get("/app/team")
    assert f'action="/app/team/{member_id}/delete"' in team_page.text
    deleted = client.post(
        f"/app/team/{member_id}/delete",
        data={"csrf_token": _csrf(team_page.text)},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/app/team"
    db_session.expire_all()
    assert db_session.get(User, member_id) is None

    blocked = client.post(
        f"/app/team/{owner.id}/delete",
        data={"csrf_token": _csrf(client.get("/app/team").text)},
        follow_redirects=False,
    )
    assert blocked.status_code == 400
    db_session.expire_all()
    assert db_session.get(User, owner.id) is not None


def test_member_with_history_cannot_be_deleted(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    _login_owner(client, db_session)
    worker = db_session.scalar(select(User).where(User.email == "worker@demo.local"))
    team_page = client.get("/app/team")
    response = client.post(
        f"/app/team/{worker.id}/delete",
        data={"csrf_token": _csrf(team_page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]
    page = client.get(response.headers["location"])
    assert "есть проверки или задачи" in page.text
    db_session.expire_all()
    assert db_session.get(User, worker.id) is not None


def test_worker_cannot_delete_team_member(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": "worker@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    tasks_page = client.get("/app/tasks")
    response = client.post(
        f"/app/team/{owner.id}/delete",
        data={"csrf_token": _csrf(tasks_page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 403
    db_session.expire_all()
    assert db_session.get(User, owner.id) is not None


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
