from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.main import app
from app.models import Lead


def _payload(**overrides: str) -> dict[str, str]:
    data = {
        "name": "Анна",
        "company": "Чистота",
        "contact": "@anna",
        "objects_count": "4-10",
        "comment": "БЦ и офисы",
        "consent": "on",
        "website": "",
        "referrer": "https://t.me/channel",
        "utm_source": "telegram",
        "utm_medium": "cpc",
        "utm_campaign": "pilot",
        "utm_content": "",
        "utm_term": "",
    }
    data.update(overrides)
    return data


def test_landing_renders_without_db():
    response = TestClient(app).get("/")

    assert response.status_code == 200
    html = response.text
    assert "Контроль качества уборки за 10 минут" in html
    assert 'lang="ru"' in html
    assert 'id="lead-form"' in html
    assert "Запустить бесплатный пилот" in html
    assert 'href="/privacy"' in html
    assert 'href="/static/css/app.css"' in html
    assert 'href="/static/favicon.svg"' in html
    assert 'property="og:image"' in html
    assert 'name="website"' in html  # honeypot
    assert "Критич" not in html
    if not get_settings().ym_counter_id:
        assert "mc.yandex.ru" not in html


def test_landing_prefills_utm_from_query():
    response = TestClient(app).get(
        "/?utm_source=telegram&utm_medium=cpc&utm_campaign=pilot"
    )

    assert response.status_code == 200
    assert 'name="utm_source" value="telegram"' in response.text
    assert 'name="utm_medium" value="cpc"' in response.text
    assert 'name="utm_campaign" value="pilot"' in response.text


def test_thanks_and_privacy_pages():
    client = TestClient(app)

    assert client.get("/thanks").status_code == 200
    privacy = client.get("/privacy")
    assert privacy.status_code == 200
    assert "Политика обработки персональных данных" in privacy.text


def test_robots_disallows_app_and_reports():
    response = TestClient(app).get("/robots.txt")

    assert response.status_code == 200
    assert "Disallow: /app/" in response.text
    assert "Disallow: /r/" in response.text


def test_submit_lead_saves_lead(client: TestClient, db_session):
    response = client.post("/lead", data=_payload(), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/thanks"

    lead = db_session.scalar(select(Lead))
    assert lead is not None
    assert lead.name == "Анна"
    assert lead.company == "Чистота"
    assert lead.contact == "@anna"
    assert lead.objects_count == "4-10"
    assert lead.comment == "БЦ и офисы"
    assert lead.utm == {
        "utm_source": "telegram",
        "utm_medium": "cpc",
        "utm_campaign": "pilot",
        "referrer": "https://t.me/channel",
    }


def test_submit_lead_allows_origin_of_app(client: TestClient, db_session):
    origin = get_settings().app_url.rstrip("/")
    response = client.post(
        "/lead", data=_payload(), headers={"Origin": origin}, follow_redirects=False
    )

    assert response.status_code == 303
    assert db_session.scalar(select(func.count()).select_from(Lead)) == 1


def test_submit_lead_rejects_foreign_origin(client: TestClient, db_session):
    response = client.post("/lead", data=_payload(), headers={"Origin": "https://evil.example"})

    assert response.status_code == 400
    assert "Не удалось отправить заявку" in response.text
    assert db_session.scalar(select(func.count()).select_from(Lead)) == 0


def test_submit_lead_honeypot_ignores_bot(client: TestClient, db_session):
    response = client.post(
        "/lead", data=_payload(website="https://spam.example"), follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/thanks"
    assert db_session.scalar(select(func.count()).select_from(Lead)) == 0


def test_submit_lead_validation_errors(client: TestClient, db_session):
    response = client.post(
        "/lead",
        data={"name": "  ", "company": "", "contact": "", "consent": ""},
    )

    assert response.status_code == 400
    html = response.text
    assert "Укажите имя" in html
    assert "Укажите компанию" in html
    assert "Оставьте телефон, Telegram или email" in html
    assert "Нужно согласие на обработку данных" in html
    assert db_session.scalar(select(func.count()).select_from(Lead)) == 0


def test_submit_lead_rejects_unknown_objects_count(client: TestClient, db_session):
    response = client.post("/lead", data=_payload(objects_count="999"))

    assert response.status_code == 400
    assert "Выберите число объектов из списка" in response.text
    assert db_session.scalar(select(func.count()).select_from(Lead)) == 0
