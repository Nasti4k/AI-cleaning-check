from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import InspectionStatus, TaskStatus
from app.models import Event, Inspection, InspectionItem, Photo, Task, Workspace
from app.seed import seed_demo


def _submitted_inspection(db_session) -> Inspection:
    assert seed_demo(db_session) is True
    inspection = db_session.scalar(
        select(Inspection).where(Inspection.status == InspectionStatus.SUBMITTED)
    )
    assert inspection is not None
    return inspection


def test_public_report_shows_inspection_photos_and_tasks(client: TestClient, db_session):
    inspection = _submitted_inspection(db_session)
    token = inspection.public_token

    response = client.get(f"/r/{token}")

    assert response.status_code == 200
    assert response.headers["x-robots-tag"] == "noindex, nofollow"
    html = response.text
    assert '<meta name="robots" content="noindex, nofollow">' in html
    assert "БЦ «Север»" in html
    assert "80%" in html
    assert "Проверка не пройдена" in html
    assert "Все пункты проверки" in html
    assert 'class="report-sheet"' in html
    assert 'class="report-row__score"' in html
    assert "Критич" not in html
    assert "report-row--critical" not in html
    assert "report-photo" in html
    assert "Расходники (мыло, бумага, полотенца) восполнены" in html
    assert "Не пополнены расходники (бумага, мыло)" in html
    assert "На полке микроволновки жирные пятна" in html
    assert "Журнал уборки" not in html
    assert "Задачи по нарушениям" in html
    assert "Мария" in html
    assert f'src="/r/{token}/photos/' in html
    assert "window.print()" in html
    assert "result-item" not in html

    db_session.expire_all()
    event = db_session.scalar(select(Event).where(Event.name == "report_viewed"))
    assert event is not None
    assert event.workspace_id == inspection.workspace_id
    assert event.meta["inspection_id"] == str(inspection.id)

    item_photo = db_session.scalar(
        select(Photo)
        .join(InspectionItem, Photo.inspection_item_id == InspectionItem.id)
        .where(InspectionItem.inspection_id == inspection.id)
    )
    assert item_photo is not None
    photo_response = client.get(f"/r/{token}/photos/{item_photo.id}")
    assert photo_response.status_code == 200
    assert photo_response.headers["content-type"].startswith("image/jpeg")

    closed_task = db_session.scalar(
        select(Task).where(
            Task.inspection_id == inspection.id,
            Task.status == TaskStatus.CLOSED,
        )
    )
    assert closed_task is not None
    assert closed_task.after_photo_id is not None
    after_response = client.get(f"/r/{token}/photos/{closed_task.after_photo_id}")
    assert after_response.status_code == 200
    assert after_response.headers["content-type"].startswith("image/jpeg")


def test_report_link_on_inspection_result(client: TestClient, db_session):
    inspection = _submitted_inspection(db_session)
    assert client.post(
        "/login",
        data={"email": "owner@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    page = client.get(f"/app/inspections/{inspection.id}/result")

    assert page.status_code == 200
    assert f'href="/r/{inspection.public_token}"' in page.text
    assert "Публичный отчёт" in page.text


def test_saved_inspections_available_from_dashboard_and_history(client: TestClient, db_session):
    inspection = _submitted_inspection(db_session)
    assert client.post(
        "/login",
        data={"email": "owner@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    dashboard = client.get("/app")
    assert dashboard.status_code == 200
    assert f'href="/app/inspections/{inspection.id}/result"' in dashboard.text
    assert f'href="/r/{inspection.public_token}"' in dashboard.text
    assert 'href="/app/inspections"' in dashboard.text

    history = client.get("/app/inspections")
    assert history.status_code == 200
    assert "БЦ «Север»" in history.text
    assert "80%" in history.text
    assert f'href="/app/inspections/{inspection.id}/result"' in history.text
    assert f'href="/r/{inspection.public_token}"' in history.text
    assert "Публичный отчёт" in history.text

    result = client.get(f"/app/inspections/{inspection.id}/result")
    assert result.status_code == 200
    assert "Публичный отчёт" in result.text


def test_inspection_history_scoped_to_workspace_and_ops_roles(client: TestClient, db_session):
    inspection = _submitted_inspection(db_session)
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
    other_history = client.get("/app/inspections")
    assert other_history.status_code == 200
    assert f"/app/inspections/{inspection.id}/result" not in other_history.text
    assert f"/r/{inspection.public_token}" not in other_history.text

    client.cookies.clear()
    assert client.post(
        "/login",
        data={"email": "worker@demo.local", "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    assert client.get("/app/inspections").status_code == 403


def test_public_report_rejects_unknown_draft_and_foreign_photos(client: TestClient, db_session):
    inspection = _submitted_inspection(db_session)
    token = inspection.public_token

    assert client.get("/r/unknown-token").status_code == 404

    draft = Inspection(
        workspace_id=inspection.workspace_id,
        point_id=inspection.point_id,
        template_id=inspection.template_id,
        inspector_id=inspection.inspector_id,
        assignee_id=inspection.assignee_id,
        status=InspectionStatus.DRAFT,
        public_token="draft-report-token",
    )
    db_session.add(draft)
    other_workspace = Workspace(name="Другая компания")
    db_session.add(other_workspace)
    db_session.flush()
    foreign_photo = Photo(
        workspace_id=other_workspace.id,
        storage_key="foreign.jpg",
        thumb_key="foreign_thumb.jpg",
    )
    unlinked_photo = Photo(
        workspace_id=inspection.workspace_id,
        storage_key="unlinked.jpg",
        thumb_key="unlinked_thumb.jpg",
    )
    db_session.add_all([foreign_photo, unlinked_photo])
    db_session.commit()

    assert client.get("/r/draft-report-token").status_code == 404
    assert client.get(f"/r/{token}/photos/{foreign_photo.id}").status_code == 404
    assert client.get(f"/r/{token}/photos/{unlinked_photo.id}").status_code == 404
