import re
import uuid
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.enums import InspectionStatus, TaskStatus
from app.models import Event, Inspection, InspectionItem, Photo, Point, Task, Template, User
from app.seed import seed_demo
from app.services import ai


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _image_bytes(color: str = "#cfd8dc") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (480, 360), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_inspection_checklist_submit_tasks_and_worker_close(
    client: TestClient, db_session, monkeypatch
):
    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        raise ai.AiError("Не удалось распознать, заполните вручную.")

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    worker = db_session.scalar(select(User).where(User.email == "worker@demo.local"))
    template = db_session.scalar(
        select(Template).where(Template.title == "Ежедневная уборка БЦ")
    )
    point = db_session.scalar(
        select(Point).where(Point.name == "БЦ «Север», офис 401")
    )
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    new_page = client.get("/app/inspections/new")
    assert new_page.status_code == 200
    response = client.post(
        "/app/inspections",
        data={
            "csrf_token": _csrf(new_page.text),
            "point_id": str(point.id),
            "template_id": str(template.id),
            "assignee_id": str(worker.id),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    location = response.headers["location"]
    inspection_id = uuid.UUID(location.rsplit("/", 1)[-1])

    page = client.get(location)
    assert page.status_code == 200
    assert "Фото журнала" in page.text
    assert "Отвечено:" in page.text
    assert "1 / 12" not in page.text
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    items = list(inspection.items)
    journal_item = next(item for item in items if item.ai_check == "journal")
    kitchen_item = next(item for item in items if "Бытовая техника" in item.text)
    journal_item_id = journal_item.id

    csrf = _csrf(page.text)
    for item in items:
        data = {"csrf_token": csrf, "answer": "yes", "comment": ""}
        files = None
        if item.id == journal_item_id:
            data = {"csrf_token": csrf, "answer": "no", "comment": "Журнал не заполнен"}
            files = {"photo": ("before.jpg", _image_bytes(), "image/jpeg")}
        elif item.id == kitchen_item.id:
            data = {
                "csrf_token": csrf,
                "answer": "no",
                "comment": "Жирные пятна на полке микроволновки",
            }
        saved = client.post(
            f"{location}/items/{item.id}",
            data=data,
            files=files,
            follow_redirects=False,
        )
        assert saved.status_code == 303

    db_session.expire_all()
    journal_item = db_session.get(InspectionItem, journal_item_id)
    assert db_session.scalar(
        select(Photo).where(Photo.inspection_item_id == journal_item_id)
    )
    assert journal_item.answer_bool is False
    assert journal_item.passed is False

    page = client.get(location)
    response = client.post(
        f"{location}/submit",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    result_location = response.headers["location"]
    assert result_location.endswith("/result")
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    assert inspection.status == InspectionStatus.SUBMITTED
    assert inspection.score_percent == 76
    assert inspection.critical_failed is False
    assert inspection.passed is False

    tasks = db_session.scalars(
        select(Task).where(Task.inspection_id == inspection.id).order_by(Task.title)
    ).all()
    assert len(tasks) == 2
    assert all(task.status == TaskStatus.OPEN for task in tasks)
    assert all(task.assignee_id == worker.id for task in tasks)
    journal_task = next(task for task in tasks if "Журнал уборки" in task.title)
    kitchen_task = next(task for task in tasks if "Бытовая техника" in task.title)
    assert journal_task.before_photo_id is not None
    assert journal_task.due_at is not None
    event_counts = dict(
        db_session.execute(select(Event.name, func.count()).group_by(Event.name)).all()
    )
    assert event_counts["inspection_completed"] == 1
    assert event_counts["task_created"] == 2

    result_page = client.get(result_location)
    assert result_page.status_code == 200
    assert "76%" in result_page.text
    assert "Проверка не пройдена" in result_page.text
    assert f'href="/r/{inspection.public_token}"' in result_page.text

    client.cookies.clear()
    assert client.post(
        "/login",
        data={"email": worker.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    tasks_page = client.get("/app/tasks")
    assert "Бытовая техника (микроволновка, холодильник) чистая" in tasks_page.text
    assert "Устранить:" not in tasks_page.text

    detail = client.get(f"/app/tasks/{kitchen_task.id}")
    assert detail.status_code == 200
    task_csrf = _csrf(detail.text)
    assert client.post(
        f"/app/tasks/{kitchen_task.id}/start",
        data={"csrf_token": task_csrf},
        follow_redirects=False,
    ).status_code == 303
    db_session.expire_all()
    kitchen_task = db_session.get(Task, kitchen_task.id)
    assert kitchen_task.status == TaskStatus.IN_PROGRESS

    no_photo = client.post(
        f"/app/tasks/{kitchen_task.id}/close",
        data={"csrf_token": task_csrf, "comment": "готово"},
        follow_redirects=False,
    )
    assert no_photo.status_code == 303
    assert "error=" in no_photo.headers["location"]
    db_session.expire_all()
    kitchen_task = db_session.get(Task, kitchen_task.id)
    assert kitchen_task.status == TaskStatus.IN_PROGRESS
    assert kitchen_task.after_photo_id is None

    closed = client.post(
        f"/app/tasks/{kitchen_task.id}/close",
        data={"csrf_token": task_csrf, "comment": "Микроволновка вымыта"},
        files={"photo": ("after.jpg", _image_bytes("#e4f2e8"), "image/jpeg")},
        follow_redirects=False,
    )
    assert closed.status_code == 303
    assert "error" not in closed.headers["location"]
    db_session.expire_all()
    kitchen_task = db_session.get(Task, kitchen_task.id)
    assert kitchen_task.status == TaskStatus.CLOSED
    assert kitchen_task.after_photo_id is not None
    assert kitchen_task.closed_at is not None
    assert kitchen_task.closed_by == worker.id
    closed_events = db_session.scalar(
        select(func.count()).select_from(Event).where(Event.name == "task_closed")
    )
    assert closed_events == 1
    photo_response = client.get(f"/app/photos/{kitchen_task.after_photo_id}")
    assert photo_response.status_code == 200
    assert photo_response.headers["content-type"].startswith("image/jpeg")

    reopen = client.post(
        f"/app/tasks/{kitchen_task.id}/reopen",
        data={"csrf_token": task_csrf},
        follow_redirects=False,
    )
    assert reopen.status_code == 403


def test_foreign_inspection_returns_404(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    inspection = db_session.scalar(
        select(Inspection).where(Inspection.status == InspectionStatus.SUBMITTED)
    )
    response = client.post(
        "/register",
        data={
            "company": "Другая компания",
            "name": "Другой владелец",
            "email": "other@example.com",
            "password": "secret123",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get(f"/app/inspections/{inspection.id}/result")
    assert page.status_code == 404
    tasks_page = client.get("/app/tasks")
    assert tasks_page.status_code == 200
    assert "Устранить:" not in tasks_page.text
