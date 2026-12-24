import re
import uuid
from datetime import timedelta
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.enums import AiCheck, InspectionStatus, TaskStatus, UserRole
from app.models import Event, Inspection, InspectionItem, Photo, Point, Task, Template, User
from app.seed import seed_demo
from app.services import ai
from app.services.ocr_parsers import expected_dates, today_msk


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _image_bytes(color: str = "#cfd8dc") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (480, 360), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_journal_ocr_fills_checklist_submit_and_task_close(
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
    assert 'name="period_days"' in new_page.text
    today = today_msk()
    response = client.post(
        "/app/inspections",
        data={
            "csrf_token": _csrf(new_page.text),
            "point_id": str(point.id),
            "template_id": str(template.id),
            "assignee_id": str(worker.id),
            "inspection_date": today.isoformat(),
            "period_days": "3",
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
    assert inspection.period_days == 3
    assert inspection.items[0].ai_check == AiCheck.JOURNAL
    journal = inspection.items[0]
    regular_items = [item for item in inspection.items if item.ai_check != AiCheck.JOURNAL]
    kitchen_items = [item for item in regular_items if item.zone == "Кухня"]
    kitchen_item = next(item for item in kitchen_items if "Бытовая техника" in item.text)
    ivan = User(
        workspace_id=owner.workspace_id,
        email="ivan@demo.local",
        password_hash=owner.password_hash,
        name="Иван",
        role=UserRole.WORKER,
        is_active=True,
    )
    db_session.add(ivan)
    db_session.commit()

    days = expected_dates(today, 3)
    fake_records = []
    for item in regular_items:
        if item.zone == "Кухня":
            employee, done = "Иван", False
        elif item.zone == "Входная группа":
            employee, done = "Иван", True
        else:
            employee, done = "Мария", True
        fake_records.append(
            {
                "date": today.isoformat(),
                "employee": employee,
                "zone": item.zone,
                "done": done,
            }
        )
    for day in days[:-1]:
        fake_records.append(
            {
                "date": day,
                "employee": "Мария",
                "zone": "Входная группа",
                "done": True,
            }
        )
    fake_records.append(
        {
            "date": (today - timedelta(days=5)).isoformat(),
            "employee": "Мария",
            "zone": kitchen_item.zone,
            "done": True,
        }
    )

    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        assert image_bytes
        return fake_records

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)

    csrf = _csrf(page.text)
    upload = client.post(
        f"{location}/items/{journal.id}",
        data={"csrf_token": csrf},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    db_session.expire_all()
    journal = db_session.get(InspectionItem, journal.id)
    assert db_session.scalar(select(Photo).where(Photo.inspection_item_id == journal.id))
    assert journal.ai_data["expected_dates"] == days
    assert journal.ai_data["missing_dates"] == []
    assert journal.ai_data["found_dates"] == days
    assert journal.ai_data["filled_total"] == len(regular_items)
    assert journal.ai_data["filled_passed"] == len(regular_items) - 2
    assert (today - timedelta(days=5)).isoformat() in journal.ai_data["journal_dates"]
    assert journal.answer_bool is True
    assert journal.passed is True
    assert journal.ai_confirmed is True
    assert journal.comment.startswith("Пропусков нет.")
    assert f"из {len(regular_items)} пунктов" in journal.comment
    ocr_events = db_session.scalar(
        select(func.count()).select_from(Event).where(Event.name == "ocr_applied")
    )
    assert ocr_events == 1

    kitchen_item = db_session.get(InspectionItem, kitchen_item.id)
    assert kitchen_item.answer_bool is False
    assert kitchen_item.passed is False
    assert "не выполнено" in kitchen_item.comment
    assert kitchen_item.ai_data["employee"] == "Иван"
    passed_item = next(
        item
        for item in inspection.items
        if item.ai_check != AiCheck.JOURNAL and item.zone == "Входная группа"
    )
    passed_item = db_session.get(InspectionItem, passed_item.id)
    assert passed_item.answer_bool is True
    assert passed_item.passed is True
    assert "Иван" in passed_item.comment
    assert passed_item.ai_data["employee"] == "Иван"
    assert passed_item.ai_confirmed is True

    page = client.get(location)
    assert "Пропусков нет." in page.text
    assert f"из {len(regular_items)} пунктов" in page.text
    assert "Даты в журнале:" in page.text
    assert 'name="period_days"' not in page.text
    assert f"/items/{journal.id}/period" not in page.text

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
    assert inspection.score_percent == 78
    assert inspection.passed is False

    tasks = db_session.scalars(
        select(Task).where(Task.inspection_id == inspection.id).order_by(Task.title)
    ).all()
    assert len(tasks) == 2
    assert all(task.status == TaskStatus.OPEN for task in tasks)
    assert all(task.assignee_id == ivan.id for task in tasks)
    kitchen_task = next(task for task in tasks if "Бытовая техника" in task.title)
    assert kitchen_task.due_at is not None

    result_page = client.get(result_location)
    assert result_page.status_code == 200
    assert "78%" in result_page.text
    assert "Проверка не пройдена" in result_page.text
    assert 'class="inspection-item__score"' in result_page.text
    assert "Критич" not in result_page.text

    client.cookies.clear()
    assert client.post(
        "/login",
        data={"email": ivan.email, "password": "demo12345"},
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
    assert kitchen_task.closed_by == ivan.id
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


def test_backdated_inspection_and_custom_period_use_inspection_date(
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
    bad_period = client.post(
        "/app/inspections",
        data={**payload, "inspection_date": today.isoformat(), "period_days": "0"},
        follow_redirects=False,
    )
    assert bad_period.status_code == 303
    assert "error=" in bad_period.headers["location"]

    future = client.post(
        "/app/inspections",
        data={
            **payload,
            "inspection_date": (today + timedelta(days=1)).isoformat(),
            "period_days": "2",
        },
        follow_redirects=False,
    )
    assert future.status_code == 303
    assert "error=" in future.headers["location"]

    inspection_date = today - timedelta(days=10)
    created = client.post(
        "/app/inspections",
        data={
            **payload,
            "inspection_date": inspection_date.isoformat(),
            "period_days": "2",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"]
    inspection_id = uuid.UUID(location.rsplit("/", 1)[-1])
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    assert inspection.inspection_date == inspection_date
    assert inspection.period_days == 2
    journal = next(item for item in inspection.items if item.ai_check == AiCheck.JOURNAL)
    regular_items = [item for item in inspection.items if item.ai_check != AiCheck.JOURNAL]

    days = expected_dates(inspection_date, 2)
    fake_records = [
        {
            "date": day,
            "employee": "Мария",
            "zone": item.zone,
            "done": True,
        }
        for day in days
        for item in regular_items
    ]

    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        assert image_bytes
        return fake_records

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)
    page = client.get(location)
    assert page.status_code == 200
    assert inspection_date.strftime("%d.%m.%Y") in page.text
    assert "период журнала: 2 дн." in page.text
    upload = client.post(
        f"{location}/items/{journal.id}",
        data={"csrf_token": _csrf(page.text)},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    db_session.expire_all()
    journal = db_session.get(InspectionItem, journal.id)
    assert journal.ai_data["expected_dates"] == days
    assert journal.ai_data["missing_dates"] == []
    assert journal.ai_data["found_dates"] == days
    assert journal.ai_data["filled_passed"] == len(regular_items)
    assert journal.ai_data["filled_total"] == len(regular_items)
    assert journal.answer_bool is True
    assert journal.passed is True
    for item in regular_items:
        refreshed = db_session.get(InspectionItem, item.id)
        assert refreshed.answer_bool is True
        assert refreshed.passed is True


def test_journal_missing_dates_sets_no_and_blocks_pass_until_manual_yes(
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
    csrf = _csrf(new_page.text)
    today = today_msk()
    created = client.post(
        "/app/inspections",
        data={
            "csrf_token": csrf,
            "point_id": str(point.id),
            "template_id": str(template.id),
            "assignee_id": str(worker.id),
            "inspection_date": today.isoformat(),
            "period_days": "2",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"]
    inspection_id = uuid.UUID(location.rsplit("/", 1)[-1])
    db_session.expire_all()
    inspection = db_session.get(Inspection, inspection_id)
    journal = next(item for item in inspection.items if item.ai_check == AiCheck.JOURNAL)
    regular_items = [item for item in inspection.items if item.ai_check != AiCheck.JOURNAL]

    fake_records = [
        {
            "date": today.isoformat(),
            "employee": "Мария",
            "zone": item.zone,
            "done": True,
        }
        for item in regular_items
    ]

    def fake_recognize(db, *, workspace_id, image_bytes, mime="image/jpeg"):
        assert image_bytes
        return fake_records

    monkeypatch.setattr(ai, "recognize_journal", fake_recognize)
    page = client.get(location)
    csrf = _csrf(page.text)
    upload = client.post(
        f"{location}/items/{journal.id}",
        data={"csrf_token": csrf},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    db_session.expire_all()
    journal = db_session.get(InspectionItem, journal.id)
    absent_day = expected_dates(today, 2)[0]
    assert journal.ai_data["missing_dates"] == [absent_day]
    assert journal.answer_bool is False
    assert journal.passed is False
    assert "Замечание: нет записей за" in journal.comment
    assert absent_day in journal.comment

    page = client.get(location)
    assert "Замечание: нет записей за" in page.text
    assert absent_day in page.text
    submit = client.post(
        f"{location}/submit",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert submit.status_code == 303
    db_session.expire_all()
    submitted = db_session.get(Inspection, inspection_id)
    assert submitted.score_percent == 100
    assert submitted.passed is False
    journal_task = db_session.scalar(
        select(Task).where(
            Task.inspection_id == inspection_id,
            Task.title.like("%Журнал уборки%"),
        )
    )
    assert journal_task is not None
    assert "нет записей" in journal_task.description

    # Новую проверку с тем же журналом можно вручную подтвердить «Да»
    second = client.post(
        "/app/inspections",
        data={
            "csrf_token": _csrf(client.get("/app/inspections/new").text),
            "point_id": str(point.id),
            "template_id": str(template.id),
            "assignee_id": str(worker.id),
            "inspection_date": today.isoformat(),
            "period_days": "2",
        },
        follow_redirects=False,
    )
    assert second.status_code == 303
    second_location = second.headers["location"]
    second_id = uuid.UUID(second_location.rsplit("/", 1)[-1])
    db_session.expire_all()
    second_inspection = db_session.get(Inspection, second_id)
    second_journal = next(
        item for item in second_inspection.items if item.ai_check == AiCheck.JOURNAL
    )
    page = client.get(second_location)
    csrf = _csrf(page.text)
    upload = client.post(
        f"{second_location}/items/{second_journal.id}",
        data={"csrf_token": csrf},
        files={"photo": ("journal.jpg", _image_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    manual_yes = client.post(
        f"{second_location}/items/{second_journal.id}",
        data={"csrf_token": csrf, "answer": "yes"},
        follow_redirects=False,
    )
    assert manual_yes.status_code == 303
    db_session.expire_all()
    second_journal = db_session.get(InspectionItem, second_journal.id)
    assert second_journal.answer_bool is True
    assert second_journal.passed is True
    page = client.get(second_location)
    submit = client.post(
        f"{second_location}/submit",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert submit.status_code == 303
    db_session.expire_all()
    submitted = db_session.get(Inspection, second_id)
    assert submitted.score_percent == 100
    assert submitted.passed is True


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
