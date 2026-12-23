from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_ok():
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_index_renders():
    response = client.get("/")

    assert response.status_code == 200
    assert "Аудит-Lite" in response.text
