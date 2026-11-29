from starlette.testclient import TestClient

from service.main import app

client = TestClient(app)


def test_home_names_the_service_and_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV", "staging")
    body = client.get("/").json()
    assert body == {"service": "hello", "environment": "staging"}


def test_healthz_is_ok():
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
