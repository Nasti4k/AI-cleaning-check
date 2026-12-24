import re
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.enums import TemplateStatus
from app.models import Event, Template, TemplateItem, User
from app.routers import templates as templates_router
from app.seed import seed_demo
from app.services.ai import TemplateDraftItemOut, TemplateDraftOut


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_template_create_update_and_publish(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    new_page = client.get("/app/templates/new")
    assert new_page.status_code == 200
    title = f"Шаблон {uuid.uuid4().hex[:6]}"
    created = client.post(
        "/app/templates",
        data={
            "csrf_token": _csrf(new_page.text),
            "title": title,
            "description": "",
            "item-0-id": "",
            "item-0-zone": "Полы",
            "item-0-text": "Полы чистые",
            "item-0-points": "5",
            "item-0-ai_check": "journal",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    edit_url = created.headers["location"]
    assert edit_url.endswith("/edit?saved=1")
    template_id = uuid.UUID(edit_url.split("/")[-2].split("?")[0])

    db_session.expire_all()
    template = db_session.get(Template, template_id)
    assert template is not None
    assert template.status == TemplateStatus.DRAFT
    assert len(template.items) == 1
    assert template.items[0].ai_check == "journal"
    assert (
        db_session.scalar(
            select(func.count()).select_from(Event).where(Event.name == "template_created")
        )
        == 1
    )

    page = client.get(edit_url)
    created_again = client.post(
        f"/app/templates/{template_id}",
        data={
            "csrf_token": _csrf(page.text),
            "title": title + " (обн.)",
            "description": "Описание",
            "item-0-id": str(template.items[0].id),
            "item-0-zone": "Полы",
            "item-0-text": "Полы чистые и сухие",
            "item-0-points": "6",
            "item-1-id": "",
            "item-1-zone": "Кухня",
            "item-1-text": "Столешницы чистые",
            "item-1-points": "4",
        },
        follow_redirects=False,
    )
    assert created_again.status_code == 303
    assert created_again.headers["location"] == f"/app/templates/{template_id}/edit?saved=1"
    db_session.expire_all()
    template = db_session.get(Template, template_id)
    assert template is not None
    assert template.title == title + " (обн.)"
    items = db_session.scalars(
        select(TemplateItem).where(TemplateItem.template_id == template.id).order_by(
            TemplateItem.order_index
        )
    ).all()
    assert [item.points for item in items] == [6, 4]
    assert items[0].critical is False

    edit_page = client.get(created_again.headers["location"])
    assert "Критичный" not in edit_page.text
    assert 'name="item-0-critical"' not in edit_page.text
    published = client.post(
        f"/app/templates/{template_id}/publish",
        data={"csrf_token": _csrf(edit_page.text)},
        follow_redirects=False,
    )
    assert published.status_code == 303
    assert published.headers["location"] == (
        f"/app/templates/{template_id}/edit?saved=1&published=1"
    )
    db_session.expire_all()
    template = db_session.get(Template, template_id)
    assert template is not None
    assert template.status == TemplateStatus.PUBLISHED
    page = client.get(published.headers["location"])
    assert "Шаблон опубликован." in page.text

    deleted = client.post(
        f"/app/templates/{template_id}/delete",
        data={"csrf_token": _csrf(client.get("/app/templates").text)},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/app/templates"
    db_session.expire_all()
    assert db_session.get(Template, template_id) is None
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(TemplateItem)
            .where(TemplateItem.template_id == template_id)
        )
        == 0
    )


def test_used_template_cannot_be_deleted(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    used = db_session.scalar(select(Template).where(Template.title == "Ежедневная уборка БЦ"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    page = client.get("/app/templates")
    response = client.post(
        f"/app/templates/{used.id}/delete",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]
    db_session.expire_all()
    assert db_session.get(Template, used.id) is not None


def test_ai_draft_prefills_template_form(client: TestClient, db_session, monkeypatch):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    page = client.get("/app/templates/new")
    assert page.status_code == 200
    assert "AI-черновик" in page.text
    assert 'name="item-0-ai_check"' in page.text
    assert "OCR журнала уборки" in page.text
    draft = TemplateDraftOut(
        title="AI-шаблон уборки БЦ",
        description="Черновик по описанию",
        items=[
            TemplateDraftItemOut(zone="Вход", text="Пункт из AI 1", points=5),
            TemplateDraftItemOut(zone="Вход", text="Пункт из AI 2", points=5),
            TemplateDraftItemOut(zone="Санузлы", text="Пункт из AI 3", points=10),
            TemplateDraftItemOut(zone="Кухня", text="Пункт из AI 4", points=8),
        ],
    )
    called: dict = {}

    def fake_draft_template(db, *, workspace_id, description, image_bytes=None, mime="image/jpeg"):
        called["description"] = description
        called["image_bytes"] = image_bytes
        return draft, False

    monkeypatch.setattr(templates_router.ai, "draft_template", fake_draft_template)
    response = client.post(
        "/app/templates/ai-draft",
        data={
            "csrf_token": _csrf(page.text),
            "ai_description": "Ежедневная уборка бизнес-центра",
        },
    )
    assert response.status_code == 200
    assert called["description"] == "Ежедневная уборка бизнес-центра"
    assert called["image_bytes"] is None
    assert "AI-черновик готов" in response.text
    assert "AI-шаблон уборки БЦ" in response.text
    assert "Пункт из AI 1" in response.text
    assert "Пункт из AI 4" in response.text
    assert response.text.count('name="item-') >= 5


def test_ai_draft_from_journal_photo_without_description(
    client: TestClient, db_session, monkeypatch
):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303

    page = client.get("/app/templates/new")
    assert page.status_code == 200
    draft = TemplateDraftOut(
        title="Уборка по журналу",
        description="",
        items=[
            TemplateDraftItemOut(zone="Санузлы", text="Зона «Санузлы» чистая", points=5),
            TemplateDraftItemOut(zone="Кухня", text="Зона «Кухня» чистая", points=5),
        ],
    )
    called: dict = {}

    def fake_draft_template(db, *, workspace_id, description, image_bytes=None, mime="image/jpeg"):
        called["description"] = description
        called["image_bytes"] = image_bytes
        called["mime"] = mime
        return draft, False

    monkeypatch.setattr(templates_router.ai, "draft_template", fake_draft_template)
    response = client.post(
        "/app/templates/ai-draft",
        data={"csrf_token": _csrf(page.text), "ai_description": ""},
        files={"ai_journal": ("journal.jpg", b"journal-image", "image/jpeg")},
    )
    assert response.status_code == 200
    assert called == {
        "description": "",
        "image_bytes": b"journal-image",
        "mime": "image/jpeg",
    }
    assert "AI распознал журнал" in response.text
    assert "Уборка по журналу" in response.text
    assert "Зона «Санузлы» чистая" in response.text
    assert '<option value="journal">' in response.text
    assert '<option value="journal" selected>' not in response.text


def test_ai_draft_requires_description_or_journal(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    owner = db_session.scalar(select(User).where(User.email == "owner@demo.local"))
    assert client.post(
        "/login",
        data={"email": owner.email, "password": "demo12345"},
        follow_redirects=False,
    ).status_code == 303
    page = client.get("/app/templates/new")
    response = client.post(
        "/app/templates/ai-draft",
        data={"csrf_token": _csrf(page.text), "ai_description": ""},
    )
    assert response.status_code == 400
    assert "Опишите объект или приложите фото журнала уборки." in response.text
