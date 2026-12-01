from datetime import timedelta
import jwt
from code.src.auth_routes import create_access_token
from code.src.config import ENCRYPTION_KEY, JWT_ALGORITHM, JWT_SECRET


def test_secrets_are_separate():
    assert JWT_SECRET.encode("utf-8") != ENCRYPTION_KEY


def test_register_and_login_json(client):
    reg_res = client.post(
        "/api/register",
        json={"email": "Alice@Example.com", "password": "strongpassword123"},
    )
    assert reg_res.status_code == 201
    reg_data = reg_res.json()
    assert reg_data["email"] == "alice@example.com"
    assert "access_token" in reg_data
    assert reg_data["token_type"] == "bearer"

    dup_res = client.post(
        "/api/register",
        json={"email": "alice@example.com", "password": "strongpassword123"},
    )
    assert dup_res.status_code == 400

    login_res = client.post(
        "/api/login",
        json={"email": "alice@example.com", "password": "strongpassword123"},
    )
    assert login_res.status_code == 200
    login_data = login_res.json()
    assert "access_token" in login_data
    assert login_data["user_id"] == reg_data["user_id"]

    decoded = jwt.decode(
        login_data["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM]
    )
    assert decoded["sub"] == reg_data["user_id"]
    assert "exp" in decoded


def test_login_invalid_credentials(client):
    client.post(
        "/api/register",
        json={"email": "bob@example.com", "password": "correctpassword"},
    )
    bad_res = client.post(
        "/api/login",
        json={"email": "bob@example.com", "password": "wrongpassword"},
    )
    assert bad_res.status_code == 401


def test_jwt_expiration_rejected(client):
    reg_res = client.post(
        "/api/register",
        json={"email": "expired@example.com", "password": "password123"},
    )
    user_id = reg_res.json()["user_id"]

    expired_token = create_access_token(
        {"sub": user_id}, expires_delta=timedelta(seconds=-10)
    )
    me_res = client.get(
        "/api/me", headers={"Authorization": f"Bearer {expired_token}"}
    )
    assert me_res.status_code == 401


def test_protected_endpoints_require_auth(client):
    assert client.get("/api/me").status_code == 401
    assert (
        client.post(
            "/api/feedback",
            json={
                "scenario": "Evening invite",
                "prediction": "Decline",
                "chosen_action": "Declined",
                "correct": True,
            },
        ).status_code
        == 401
    )
    assert client.get("/api/feedback").status_code == 401
    assert client.get("/api/auth/google").status_code == 401
    assert client.get("/api/calendar/status").status_code == 401
    assert client.get("/api/calendar/events").status_code == 401
    assert client.post("/api/calendar/sync").status_code == 401
    assert client.post("/api/calendar/disconnect").status_code == 401
