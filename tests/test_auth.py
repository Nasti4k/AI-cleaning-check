import re

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Event, Task, User, UserSession, Workspace
from app.security import verify_password
from app.seed import seed_demo


def _register_payload(**overrides: str) -> dict[str, str]:
    data = {
        "company": "Чистота",
        "name": "Ольга",
        "email": "Owner@Example.com",
        "password": "secret123",
    }
    data.update(overrides)
    return data


def _csrf_from_page(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_auth_pages_render(client: TestClient):
    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert "demo12345" in login_page.text
    assert "inspector@demo.local" not in login_page.text

    register_page = client.get("/register")
    assert register_page.status_code == 200
    assert "Регистрация компании" in register_page.text


def test_register_creates_workspace_owner_session_and_event(client: TestClient, db_session):
    response = client.post("/register", data=_register_payload(), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/app"
    cookie_header = response.headers.get("set-cookie", "")
    assert "audit_session=" in cookie_header
    assert "HttpOnly" in cookie_header

    workspace = db_session.scalar(select(Workspace))
    assert workspace is not None
    assert workspace.name == "Чистота"

    user = db_session.scalar(select(User))
    assert user is not None
    assert user.email == "owner@example.com"
    assert user.role == "owner"
    assert user.name == "Ольга"
    assert user.password_hash != "secret123"
    assert verify_password(user.password_hash, "secret123")

    session = db_session.scalar(select(UserSession))
    assert session is not None
    assert session.user_id == user.id
    assert session.csrf_token

    event = db_session.scalar(select(Event))
    assert event is not None
    assert event.name == "user_registered"
    assert event.workspace_id == workspace.id
    assert event.user_id == user.id

    page = client.get("/app")
    assert page.status_code == 200
    assert "Сводка по объектам" in page.text
    assert "Чистота" in page.text
    assert "Ольга" in page.text


def test_register_rejects_duplicate_email_case_insensitive(client: TestClient, db_session):
    first = client.post("/register", data=_register_payload(), follow_redirects=False)
    assert first.status_code == 303

    second = client.post(
        "/register",
        data=_register_payload(email="OWNER@example.com"),
        follow_redirects=False,
    )

    assert second.status_code == 400
    assert "Пользователь с таким email уже зарегистрирован" in second.text
    assert db_session.scalar(select(func.count()).select_from(Workspace)) == 1
    assert db_session.scalar(select(func.count()).select_from(User)) == 1


def test_register_validation_errors(client: TestClient, db_session):
    response = client.post(
        "/register",
        data={"company": "", "name": "", "email": "not-an-email", "password": "123"},
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "Укажите название компании" in response.text
    assert "Укажите имя" in response.text
    assert "Укажите корректный email" in response.text
    assert "Пароль — минимум 8 символов" in response.text
    assert db_session.scalar(select(func.count()).select_from(Workspace)) == 0


def test_register_rejects_foreign_origin(client: TestClient, db_session):
    response = client.post(
        "/register",
        data=_register_payload(),
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "Не удалось создать аккаунт" in response.text
    assert db_session.scalar(select(func.count()).select_from(Workspace)) == 0


def test_app_requires_login_redirects(client: TestClient):
    for path in ("/app", "/app/tasks"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"


def test_login_logout_and_session_rotation(client: TestClient, db_session):
    client.post("/register", data=_register_payload(), follow_redirects=False)
    page = client.get("/app")
    csrf = _csrf_from_page(page.text)

    logout = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    assert logout.status_code == 303
    assert logout.headers["location"] == "/"
    assert db_session.scalar(select(func.count()).select_from(UserSession)) == 0
    assert client.get("/app", follow_redirects=False).status_code == 303

    bad = client.post(
        "/login",
        data={"email": "owner@example.com", "password": "wrong-password"},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert "Неверный email или пароль" in bad.text
    assert db_session.scalar(select(func.count()).select_from(UserSession)) == 0

    good = client.post(
        "/login",
        data={"email": "OWNER@example.com", "password": "secret123"},
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert good.headers["location"] == "/app"
    assert "audit_session=" in good.headers.get("set-cookie", "")
    assert db_session.scalar(select(func.count()).select_from(UserSession)) == 1
    assert client.get("/app").status_code == 200


def test_logout_rejects_bad_csrf(client: TestClient, db_session):
    client.post("/register", data=_register_payload(), follow_redirects=False)

    response = client.post("/logout", data={"csrf_token": "bad"}, follow_redirects=False)

    assert response.status_code == 403
    assert db_session.scalar(select(func.count()).select_from(UserSession)) == 1


def test_seed_is_idempotent_and_worker_goes_to_own_tasks(client: TestClient, db_session):
    assert seed_demo(db_session) is True
    assert seed_demo(db_session) is False

    assert db_session.scalar(select(func.count()).select_from(Workspace)) == 1
    assert db_session.scalar(select(func.count()).select_from(User)) == 2
    assert "owner@demo.local" in client.get("/login").text

    login = client.post(
        "/login",
        data={"email": "worker@demo.local", "password": "demo12345"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    dashboard = client.get("/app", follow_redirects=False)
    assert dashboard.status_code == 303
    assert dashboard.headers["location"] == "/app/tasks"

    tasks = client.get("/app/tasks")
    assert tasks.status_code == 200
    assert "Мои задачи" in tasks.text
    assert "Расходники (мыло, бумага, полотенца) восполнены" in tasks.text
    assert "Устранить:" not in tasks.text
    assert db_session.scalar(select(func.count()).select_from(Task)) == 2
