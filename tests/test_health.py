from fastapi.testclient import TestClient

from app.main import app


def test_health() -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_swagger_trailing_slash() -> None:
    client = TestClient(app)

    assert client.get("/docs/", follow_redirects=False).status_code == 200
    assert client.get("/docs", follow_redirects=False).headers["location"].endswith("/docs/")
