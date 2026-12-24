from sqlalchemy import select

from app.config import get_settings
from app.models import AiRun, Workspace
from app.services import ai


def test_recognize_journal_without_key_logs_error_and_gives_fallback(db_session, monkeypatch):
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_VISION_MODEL", raising=False)
    get_settings.cache_clear()
    workspace = Workspace(name="Тест")
    db_session.add(workspace)
    db_session.commit()

    try:
        ai.recognize_journal(
            db_session,
            workspace_id=workspace.id,
            image_bytes=b"fake-image",
            mime="image/jpeg",
        )
    except ai.AiError as exc:
        assert exc.message == "Не удалось распознать, заполните вручную."
    else:
        raise AssertionError("Ожидалась ошибка AI")

    run = db_session.scalar(select(AiRun))
    assert run is not None
    assert run.kind == "journal"
    assert run.status == "error"
    assert run.workspace_id == workspace.id


def test_draft_template_without_key_returns_fallback(db_session, monkeypatch):
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_TEXT_MODEL", raising=False)
    monkeypatch.delenv("AI_VISION_MODEL", raising=False)
    get_settings.cache_clear()
    workspace = Workspace(name="Тест")
    db_session.add(workspace)
    db_session.commit()

    draft, used_fallback = ai.draft_template(
        db_session,
        workspace_id=workspace.id,
        description="Ежедневная уборка бизнес-центра: санузлы, кухня, входная группа",
    )

    assert used_fallback is True
    assert 5 <= len(draft.items) <= 20
    assert all("журнал" not in item.text.lower() for item in draft.items)
    run = db_session.scalar(select(AiRun).where(AiRun.kind == "template"))
    assert run is not None
    assert run.status == "error"


def test_draft_template_fallback_uses_journal_zones(db_session, monkeypatch):
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_TEXT_MODEL", raising=False)
    monkeypatch.delenv("AI_VISION_MODEL", raising=False)
    get_settings.cache_clear()
    workspace = Workspace(name="Тест")
    db_session.add(workspace)
    db_session.commit()

    monkeypatch.setattr(
        ai,
        "recognize_journal",
        lambda db, *, workspace_id, image_bytes, mime="image/jpeg": [
            {"date": "2026-12-22", "zone": "Санузлы"},
            {"date": "2026-12-23", "zone": "Кухня"},
            {"date": "2026-12-23", "zone": "санузлы"},
        ],
    )

    draft, used_fallback = ai.draft_template(
        db_session,
        workspace_id=workspace.id,
        description="",
        image_bytes=b"fake-image",
    )

    assert used_fallback is True
    assert [item.zone for item in draft.items] == ["Санузлы", "Кухня"]
    assert len(draft.items) == 2


def test_template_draft_item_clamps_points():
    item = ai.TemplateDraftItemOut(text="Пункт", points=15)
    assert item.points == 10
    item = ai.TemplateDraftItemOut(text="Пункт", points=0)
    assert item.points == 1


def test_parse_json_content_salvages_malformed_prefix():
    content = '{": {": {"records": [{"date": "2026-12-23"}], "unreadable": false}}'
    parsed = ai._parse_json_content(content, expected_keys=("records", "unreadable"))
    assert parsed["records"][0]["date"] == "2026-12-23"
    assert parsed["unreadable"] is False
    assert ai._parse_json_content(
        '```json\n{"records": [], "unreadable": true}\n```',
        expected_keys=("records", "unreadable"),
    ) == {
        "records": [],
        "unreadable": True,
    }
    parsed = ai._parse_json_content(
        '{"/records": [{"date": "2026-12-23"}], "unreadable": false}',
        expected_keys=("records", "unreadable"),
    )
    assert parsed["records"][0]["date"] == "2026-12-23"


def test_zones_from_records_deduplicates_across_dates():
    records = [
        {"date": "2026-12-22", "zone": "Санузлы"},
        {"date": "2026-12-23", "zone": "санузлы"},
        {"date": "2026-12-23", "zone": "Кухня, Входная группа"},
        {"date": "2026-12-23", "zone": "Кухня / Входная группа"},
        {"date": "2026-12-23", "zone": ""},
    ]
    assert ai._zones_from_records(records) == ["Санузлы", "Кухня", "Входная группа"]


def test_normalize_template_draft_does_not_duplicate_journal_zones():
    draft = ai.TemplateDraftOut(
        title="Шаблон",
        description="",
        items=[
            ai.TemplateDraftItemOut(zone="Санузлы", text="Сантехника чистая", points=10),
            ai.TemplateDraftItemOut(zone="Санузлы", text="Расходники есть", points=5),
            ai.TemplateDraftItemOut(zone="Кухня", text="Столешницы чистые", points=8),
            ai.TemplateDraftItemOut(zone="Входная группа", text="Полы чистые", points=8),
            ai.TemplateDraftItemOut(zone="Документация", text="Лишний пункт", points=10),
        ],
    )
    normalized = ai._normalize_template_draft(draft, zones=["Санузлы", "Кухня", "Входная группа"])
    assert [item.zone for item in normalized.items] == ["Санузлы", "Кухня", "Входная группа"]
    assert len(normalized.items) == 3


def test_normalize_template_draft_from_journal_drops_extra_zones_without_padding():
    draft = ai.TemplateDraftOut(
        title="Шаблон",
        description="",
        items=[
            ai.TemplateDraftItemOut(zone="Санузлы", text="Сантехника чистая", points=10),
            ai.TemplateDraftItemOut(zone="Кухня", text="Столешницы чистые", points=8),
            ai.TemplateDraftItemOut(zone="Кабинеты", text="Полы чистые", points=8),
        ],
    )
    normalized = ai._normalize_template_draft(draft, zones=["Санузлы", "Кухня"])
    assert [item.zone for item in normalized.items] == ["Санузлы", "Кухня"]
    assert len(normalized.items) == 2
