import re
import uuid
from datetime import timedelta
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.enums import AiCheck, InspectionStatus, PhotoKind, TaskStatus
from app.models import Event, Inspection, InspectionItem, Photo, Point, Task, Template, User
from app.seed import seed_demo
from app.services import ai
from app.services.ocr_parsers import today_msk
from app.services.storage import save_image


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _image_bytes(color: str = "#cfd8dc") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (480, 360), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_ocr_journal_apply_submit_and_task_close(client: TestClient, db_session, monkeypatch):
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
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    journal = next(item for item in inspection.items if item.ai_check == AiCheck.JOURNAL)

    today = today_msk()
    missing_day = today - timedelta(days=3)
    fake_records = [
        {
            "date": (today - timedelta(days=offset)).isoformat(),
            "employee": "Мария",
            "zone": "Входная группа",
        }
        for offset in range(7)
        if offset != 3
    ]

    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        assert image_bytes
        return fake_records

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)

    csrf = _csrf(page.text)
    upload = client.post(
        f"{location}/items/{journal.id}",
        data={"csrf_token": csrf, "answer": "", "comment": ""},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    db_session.expire_all()
    journal = db_session.get(InspectionItem, journal.id)
    assert db_session.scalar(select(Photo).where(Photo.inspection_item_id == journal.id))
    assert journal.ai_data["missing_dates"] == [missing_day.isoformat()]
    assert journal.answer_bool is False
    assert journal.passed is False
    assert journal.ai_confirmed is True
    assert "Пропущены записи" in journal.comment
    ocr_events = db_session.scalar(
        select(func.count()).select_from(Event).where(Event.name == "ocr_applied")
    )
    assert ocr_events == 1

    page = client.get(location)
    assert "Пропущены записи" in page.text
    assert missing_day.isoformat() in page.text
    assert "Применить" not in page.text

    inspection = db_session.get(Inspection, inspection_id)
    for item in inspection.items:
        if item.id == journal.id:
            continue
        item.answer_bool = True
        item.passed = True
        if item.required_photo:
            saved = save_image(_image_bytes("#e8f0e8"), owner.workspace_id)
            db_session.add(
                Photo(
                    workspace_id=owner.workspace_id,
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
    db_session.commit()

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
    assert inspection.score_percent == 88
    assert inspection.critical_failed is False
    assert inspection.passed is False

    task = db_session.scalar(select(Task).where(Task.inspection_id == inspection.id))
    assert task is not None
    assert task.status == TaskStatus.OPEN
    assert task.assignee_id == worker.id
    assert task.title.startswith("Устранить: Журнал уборки")
    assert task.due_at is not None
    event_counts = dict(
        db_session.execute(select(Event.name, func.count()).group_by(Event.name)).all()
    )
    assert event_counts["inspection_completed"] == 1
    assert event_counts["task_created"] == 1

    result_page = client.get(result_location)
    assert result_page.status_code == 200
    assert "88%" in result_page.text
    assert "Проверка не пройдена" in result_page.text
    assert 'class="inspection-item__score"' in result_page.text
    assert "Критич" not in result_page.text

    client.cookies.clear()
    assert client.post(
        "/login",
        data={"email": worker.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    tasks_page = client.get("/app/tasks")
    assert "Журнал уборки ведётся ежедневно" in tasks_page.text
    assert "Устранить:" not in tasks_page.text

    detail = client.get(f"/app/tasks/{task.id}")
    assert detail.status_code == 200
    task_csrf = _csrf(detail.text)
    assert client.post(
        f"/app/tasks/{task.id}/start",
        data={"csrf_token": task_csrf},
        follow_redirects=False,
    ).status_code == 303
    db_session.expire_all()
    task = db_session.get(Task, task.id)
    assert task.status == TaskStatus.IN_PROGRESS

    no_photo = client.post(
        f"/app/tasks/{task.id}/close",
        data={"csrf_token": task_csrf, "comment": "готово"},
        follow_redirects=False,
    )
    assert no_photo.status_code == 303
    assert "error=" in no_photo.headers["location"]
    db_session.expire_all()
    task = db_session.get(Task, task.id)
    assert task.status == TaskStatus.IN_PROGRESS
    assert task.after_photo_id is None

    closed = client.post(
        f"/app/tasks/{task.id}/close",
        data={"csrf_token": task_csrf, "comment": "Журнал восстановлен"},
        files={"photo": ("after.jpg", _image_bytes("#e4f2e8"), "image/jpeg")},
        follow_redirects=False,
    )
    assert closed.status_code == 303
    assert "error" not in closed.headers["location"]
    db_session.expire_all()
    task = db_session.get(Task, task.id)
    assert task.status == TaskStatus.CLOSED
    assert task.after_photo_id is not None
    assert task.closed_at is not None
    assert task.closed_by == worker.id
    closed_events = db_session.scalar(
        select(func.count()).select_from(Event).where(Event.name == "task_closed")
    )
    assert closed_events == 1
    photo_response = client.get(f"/app/photos/{task.after_photo_id}")
    assert photo_response.status_code == 200
    assert photo_response.headers["content-type"].startswith("image/jpeg")

    reopen = client.post(
        f"/app/tasks/{task.id}/reopen",
        data={"csrf_token": task_csrf},
        follow_redirects=False,
    )
    assert reopen.status_code == 403


def test_backdated_inspection_uses_its_date_for_journal_ocr(
    client: TestClient, db_session, monkeypatch
):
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
    csrf = _csrf(new_page.text)
    today = today_msk()
    payload = {
        "csrf_token": csrf,
        "point_id": str(point.id),
        "template_id": str(template.id),
        "assignee_id": str(worker.id),
    }
    future = client.post(
        "/app/inspections",
        data={**payload, "inspection_date": (today + timedelta(days=1)).isoformat()},
        follow_redirects=False,
    )
    assert future.status_code == 303
    assert "error=" in future.headers["location"]

    inspection_date = today - timedelta(days=10)
    created = client.post(
        "/app/inspections",
        data={**payload, "inspection_date": inspection_date.isoformat()},
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"]
    inspection_id = uuid.UUID(location.rsplit("/", 1)[-1])
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    assert inspection.inspection_date == inspection_date
    journal = next(item for item in inspection.items if item.ai_check == AiCheck.JOURNAL)

    missing_day = inspection_date - timedelta(days=2)
    fake_records = [
        {
            "date": (inspection_date - timedelta(days=offset)).isoformat(),
            "employee": "Мария",
            "zone": "Входная группа",
        }
        for offset in range(7)
        if offset != 2
    ]

    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        assert image_bytes
        return fake_records

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)
    page = client.get(location)
    assert page.status_code == 200
    assert inspection_date.strftime("%d.%m.%Y") in page.text
    upload = client.post(
        f"{location}/items/{journal.id}",
        data={"csrf_token": _csrf(page.text), "answer": "", "comment": ""},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    db_session.expire_all()
    journal = db_session.get(InspectionItem, journal.id)
    assert journal.ai_data["missing_dates"] == [missing_day.isoformat()]
    assert journal.ai_data["expected_dates"][-1] == inspection_date.isoformat()
    assert journal.answer_bool is False
    assert journal.passed is False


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
