from datetime import datetime, timedelta, timezone
from code.src.calendar import store_user_tokens
from code.src.models import OAuthToken


class _MockResponse:
    def __init__(self, status_code: int, json_data: dict, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def json(self):
        return self._json_data


def _register_and_connect(client, db_session, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    user_data = res.json()
    store_user_tokens(
        user_data["user_id"],
        {
            "access_token": "initial-access-token",
            "refresh_token": "initial-refresh-token",
            "expires_in": 3600,
        },
        db_session,
    )
    return user_data


def test_calendar_sync_ttl_cache_and_force_refresh(client, db_session, monkeypatch):
    user = _register_and_connect(client, db_session, "synccache@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    get_calls = {"count": 0}

    def mock_get(url, headers=None, params=None, timeout=15.0):
        get_calls["count"] += 1
        return _MockResponse(
            200,
            {
                "items": [
                    {
                        "id": f"evt-{get_calls['count']}",
                        "summary": f"Sync Event #{get_calls['count']}",
                        "start": {"dateTime": "2026-12-03T09:00:00Z"},
                        "end": {"dateTime": "2026-12-03T10:00:00Z"},
                    }
                ]
            },
        )

    monkeypatch.setattr("code.src.calendar.httpx.get", mock_get)

    first = client.get("/api/calendar/events", headers=headers)
    assert first.status_code == 200
    assert first.json()["cached"] is False
    assert first.json()["count"] == 1
    assert get_calls["count"] == 1

    # Second GET uses 5-minute TTL cache without calling Google API
    second = client.get("/api/calendar/events", headers=headers)
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert get_calls["count"] == 1

    # Manual POST /api/calendar/sync forces fresh API call
    manual = client.post("/api/calendar/sync", headers=headers)
    assert manual.status_code == 200
    assert manual.json()["cached"] is False
    assert manual.json()["events"][0]["summary"] == "Sync Event #2"
    assert get_calls["count"] == 2


def test_expired_access_token_auto_refreshes(client, db_session, monkeypatch):
    user = _register_and_connect(client, db_session, "refresh@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    token_row = (
        db_session.query(OAuthToken)
        .filter(OAuthToken.user_id == user["user_id"])
        .first()
    )
    token_row.expires_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(
        tzinfo=None
    )
    db_session.commit()

    def mock_post(url, data=None, params=None, headers=None, json=None, timeout=15.0):
        assert data["grant_type"] == "refresh_token"
        assert data["refresh_token"] == "initial-refresh-token"
        return _MockResponse(
            200, {"access_token": "refreshed-access-token", "expires_in": 3600}
        )

    def mock_get(url, headers=None, params=None, timeout=15.0):
        assert headers["Authorization"] == "Bearer refreshed-access-token"
        return _MockResponse(200, {"items": []})

    monkeypatch.setattr("code.src.calendar.httpx.post", mock_post)
    monkeypatch.setattr("code.src.calendar.httpx.get", mock_get)

    res = client.post("/api/calendar/sync", headers=headers)
    assert res.status_code == 200


def test_event_creation_requires_confirmation_and_disconnect_revokes(
    client, db_session, monkeypatch
):
    user = _register_and_connect(client, db_session, "createev@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    unconfirmed = client.post(
        "/api/calendar/events",
        headers=headers,
        json={
            "summary": "Unconfirmed Task",
            "start_time": "2026-12-03T14:00:00Z",
            "end_time": "2026-12-03T15:00:00Z",
            "confirmed": False,
        },
    )
    assert unconfirmed.status_code == 400

    def mock_post(url, data=None, params=None, headers=None, json=None, timeout=15.0):
        if "calendar/v3" in url:
            return _MockResponse(
                201,
                {
                    "id": "created-1",
                    "summary": json["summary"],
                    "start": json["start"],
                    "end": json["end"],
                },
            )
        if "oauth2.googleapis.com/revoke" in url:
            return _MockResponse(200, {})
        raise AssertionError(f"Unexpected POST url: {url}")

    monkeypatch.setattr("code.src.calendar.httpx.post", mock_post)

    confirmed = client.post(
        "/api/calendar/events",
        headers=headers,
        json={
            "summary": "Deep Work Block",
            "start_time": "2026-12-03T14:00:00Z",
            "end_time": "2026-12-03T15:00:00Z",
            "confirmed": True,
        },
    )
    assert confirmed.status_code == 201
    assert confirmed.json()["event"]["summary"] == "Deep Work Block"

    disc = client.post("/api/calendar/disconnect", headers=headers)
    assert disc.status_code == 200
    assert disc.json()["disconnected"] is True
    assert disc.json()["revoked_remotely"] is True

    status_after = client.get("/api/calendar/status", headers=headers).json()
    assert status_after["connected"] is False
