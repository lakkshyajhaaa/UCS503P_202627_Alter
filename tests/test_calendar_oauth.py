from urllib.parse import parse_qs, urlparse
from code.src.calendar import decrypt_token, encrypt_token
from code.src.models import OAuthToken


class _MockResponse:
    def __init__(self, status_code: int, json_data: dict, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def json(self):
        return self._json_data


def _register_user(client, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    return res.json()


def test_token_encryption_roundtrip():
    plaintext = "ya29.super-secret-google-token"
    encrypted = encrypt_token(plaintext)
    assert isinstance(encrypted, bytes)
    assert plaintext.encode("utf-8") not in encrypted
    assert decrypt_token(encrypted) == plaintext


def test_oauth_start_and_callback_identifies_user_without_bearer(
    client, db_session, monkeypatch
):
    user = _register_user(client, "oauthuser@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    start_res = client.get("/api/auth/google", headers=headers)
    assert start_res.status_code == 200
    start_data = start_res.json()
    assert "auth_url" in start_data
    assert "oauth_state_nonce" in client.cookies

    parsed = urlparse(start_data["auth_url"])
    qs = parse_qs(parsed.query)
    state_param = qs["state"][0]
    assert qs["client_id"][0] == "test-google-client-id"
    assert qs["access_type"][0] == "offline"

    def mock_post(url, data=None, params=None, headers=None, json=None, timeout=15.0):
        assert "oauth2.googleapis.com/token" in url
        assert data["code"] == "mock-auth-code"
        return _MockResponse(
            200,
            {
                "access_token": "mock-access-token-123",
                "refresh_token": "mock-refresh-token-456",
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/calendar.events",
            },
        )

    def mock_get(url, headers=None, params=None, timeout=15.0):
        assert headers["Authorization"] == "Bearer mock-access-token-123"
        return _MockResponse(
            200,
            {
                "items": [
                    {
                        "id": "evt-1",
                        "summary": "OS Study Block",
                        "start": {"dateTime": "2026-12-02T10:00:00Z"},
                        "end": {"dateTime": "2026-12-02T11:30:00Z"},
                    }
                ]
            },
        )

    monkeypatch.setattr("code.src.calendar.httpx.post", mock_post)
    monkeypatch.setattr("code.src.calendar.httpx.get", mock_get)

    # Browser callback from Google has NO Authorization Bearer header, only cookie + state
    cb_res = client.get(
        f"/api/auth/google/callback?code=mock-auth-code&state={state_param}",
        follow_redirects=False,
    )
    assert cb_res.status_code == 200
    cb_data = cb_res.json()
    assert cb_data["status"] == "connected"
    assert cb_data["user_id"] == user["user_id"]
    assert cb_data["auto_synced"] is True
    assert cb_data["events_count"] == 1

    stored = (
        db_session.query(OAuthToken)
        .filter(OAuthToken.user_id == user["user_id"])
        .first()
    )
    assert stored is not None
    assert b"mock-access-token-123" not in stored.encrypted_access_token
    assert b"mock-refresh-token-456" not in stored.encrypted_refresh_token
    assert decrypt_token(stored.encrypted_access_token) == "mock-access-token-123"
    assert decrypt_token(stored.encrypted_refresh_token) == "mock-refresh-token-456"

    # Replaying the exact same OAuth state must fail
    replay_res = client.get(
        f"/api/auth/google/callback?code=mock-auth-code&state={state_param}",
        follow_redirects=False,
    )
    assert replay_res.status_code == 400


def test_oauth_state_validation_rejects_missing_and_mismatched_state(client):
    user = _register_user(client, "statetest@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    start_res = client.get("/api/auth/google", headers=headers)
    valid_state = start_res.json()["state"]

    # Tampered state
    bad_res = client.get(
        "/api/auth/google/callback?code=abc&state=tampered.jwt.value",
        follow_redirects=False,
    )
    assert bad_res.status_code == 400

    # Missing cookie
    client.cookies.clear()
    no_cookie_res = client.get(
        f"/api/auth/google/callback?code=abc&state={valid_state}",
        follow_redirects=False,
    )
    assert no_cookie_res.status_code == 400


def test_per_user_token_isolation(client, db_session, monkeypatch):
    user_a = _register_user(client, "isoa@example.com")
    user_b = _register_user(client, "isob@example.com")

    client.get(
        "/api/auth/google",
        headers={"Authorization": f"Bearer {user_a['access_token']}"},
    )
    state_a = parse_qs(
        urlparse(
            client.get(
                "/api/auth/google",
                headers={"Authorization": f"Bearer {user_a['access_token']}"},
            ).json()["auth_url"]
        ).query
    )["state"][0]

    monkeypatch.setattr(
        "code.src.calendar.httpx.post",
        lambda *args, **kwargs: _MockResponse(
            200,
            {
                "access_token": "user-a-access",
                "refresh_token": "user-a-refresh",
                "expires_in": 3600,
            },
        ),
    )
    monkeypatch.setattr(
        "code.src.calendar.httpx.get",
        lambda *args, **kwargs: _MockResponse(200, {"items": []}),
    )

    assert (
        client.get(
            f"/api/auth/google/callback?code=c1&state={state_a}",
            follow_redirects=False,
        ).status_code
        == 200
    )

    status_a = client.get(
        "/api/calendar/status",
        headers={"Authorization": f"Bearer {user_a['access_token']}"},
    ).json()
    status_b = client.get(
        "/api/calendar/status",
        headers={"Authorization": f"Bearer {user_b['access_token']}"},
    ).json()
    assert status_a["connected"] is True
    assert status_b["connected"] is False

    events_b = client.get(
        "/api/calendar/events",
        headers={"Authorization": f"Bearer {user_b['access_token']}"},
    )
    assert events_b.status_code == 400


def test_missing_google_credentials_returns_clear_error(client, monkeypatch):
    user = _register_user(client, "nocreds@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    monkeypatch.setattr("code.src.calendar.GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr("code.src.calendar.GOOGLE_CLIENT_SECRET", "")

    res = client.get("/api/auth/google", headers=headers)
    assert res.status_code == 503
    assert "GOOGLE_CLIENT_ID" in res.json()["detail"]


def test_oauth_callback_browser_redirects_to_account_settings(
    client, monkeypatch
):
    user = _register_user(client, "browserredir@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    start_res = client.get("/api/auth/google", headers=headers)
    assert start_res.status_code == 200
    state_param = parse_qs(urlparse(start_res.json()["auth_url"]).query)["state"][0]

    monkeypatch.setattr(
        "code.src.calendar.httpx.post",
        lambda *args, **kwargs: _MockResponse(
            200,
            {
                "access_token": "redir-access",
                "refresh_token": "redir-refresh",
                "expires_in": 3600,
            },
        ),
    )
    monkeypatch.setattr(
        "code.src.calendar.httpx.get",
        lambda *args, **kwargs: _MockResponse(
            200,
            {
                "items": [
                    {
                        "id": "e1",
                        "summary": "Standup",
                        "start": {"dateTime": "2026-12-03T10:00:00Z"},
                        "end": {"dateTime": "2026-12-03T10:30:00Z"},
                    }
                ]
            },
        ),
    )

    cb_res = client.get(
        f"/api/auth/google/callback?code=c-browser&state={state_param}",
        headers={"Accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert cb_res.status_code == 302
    assert (
        cb_res.headers["location"]
        == "/app/settings/account/index.html?calendar=connected&synced=1"
    )
    page_res = client.get(cb_res.headers["location"])
    assert page_res.status_code == 200
