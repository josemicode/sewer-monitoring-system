import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    api.Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    api.app.dependency_overrides[api.get_db] = override_get_db
    try:
        with TestClient(api.app) as test_client:
            test_client.session_factory = TestSession
            yield test_client
    finally:
        api.app.dependency_overrides.clear()


def create_user(client, username="tester", password="correcthorse"):
    response = client.post("/users/", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def login(client, username="tester", password="correcthorse"):
    response = client.post("/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_create_user_hashes_password(client):
    create_user(client)

    with client.session_factory() as db:
        user = db.query(api.User).filter_by(username="tester").one()
        assert user.password_hash != "correcthorse"
        assert api.is_password_hash(user.password_hash)
        assert api.verify_password("correcthorse", user.password_hash)


def test_create_user_rejects_short_password(client):
    response = client.post("/users/", json={"username": "tester", "password": "short"})
    assert response.status_code == 422


def test_login_issues_bearer_token_and_rejects_bad_password(client):
    create_user(client)

    data = login(client)
    assert data["username"] == "tester"
    assert data["access_token"]
    assert data["token_type"] == "bearer"

    response = client.post("/login", json={"username": "tester", "password": "wrongpassword"})
    assert response.status_code == 401


def test_login_upgrades_legacy_plaintext_password_hash(client):
    create_user(client)
    with client.session_factory() as db:
        user = db.query(api.User).filter_by(username="tester").one()
        user.password_hash = "correcthorse"
        db.commit()

    login(client)

    with client.session_factory() as db:
        user = db.query(api.User).filter_by(username="tester").one()
        assert api.is_password_hash(user.password_hash)


def test_protected_rest_endpoints_require_token(client):
    create_user(client)
    token = login(client)["access_token"]

    protected = [
        ("get", "/system/status", None),
        ("get", "/history/raw", {"sensor_id": "sensor_0", "start_date": "-1d"}),
        ("get", "/history/aggregated", {"start_date": "-1d"}),
        ("post", "/acknowledge/1", None),
    ]

    for method, path, params in protected:
        if method == "get":
            response = client.get(path, params=params)
        else:
            response = client.post(path)
        assert response.status_code == 401, (path, response.text)

        if method == "get":
            response = client.get(path, params=params, headers=auth_headers(token))
        else:
            response = client.post(path, headers=auth_headers(token))
        assert response.status_code != 401, (path, response.text)


def test_logout_revokes_session(client):
    create_user(client)
    token = login(client)["access_token"]

    response = client.post("/logout", headers=auth_headers(token))
    assert response.status_code == 200

    response = client.get("/system/status", headers=auth_headers(token))
    assert response.status_code == 401


def test_expired_token_rejected(client):
    create_user(client)
    token = login(client)["access_token"]

    with client.session_factory() as db:
        session = db.query(api.AuthSession).one()
        session.expires_at = api.utcnow() - timedelta(seconds=1)
        db.commit()

    response = client.get("/system/status", headers=auth_headers(token))
    assert response.status_code == 401


def test_cors_only_allows_configured_origin(client):
    allowed = api.CORS_ALLOW_ORIGINS[0]
    response = client.options(
        "/system/status",
        headers={
            "Origin": allowed,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == allowed

    response = client.options(
        "/system/status",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.headers.get("access-control-allow-origin") is None


def test_websocket_requires_valid_token(client, monkeypatch):
    create_user(client)
    token = login(client)["access_token"]

    kafka_consumer = MagicMock()

    async def fake_start():
        return None

    async def fake_stop():
        return None

    kafka_consumer.start = fake_start
    kafka_consumer.stop = fake_stop
    kafka_consumer.__aiter__.return_value = iter(())
    monkeypatch.setattr(api, "AIOKafkaConsumer", lambda *args, **kwargs: kafka_consumer)

    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass

    with client.websocket_connect(f"/ws?access_token={token}") as websocket:
        assert websocket is not None


def test_verify_password_handles_invalid_hash():
    assert not api.verify_password("password", "$2b$not-a-valid-hash")
