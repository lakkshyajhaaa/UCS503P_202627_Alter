def _register_user(client, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    return res.json()


def test_feedback_storage_and_user_isolation(client):
    user_a = _register_user(client, "usera@example.com")
    user_b = _register_user(client, "userb@example.com")

    headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    post_res = client.post(
        "/api/feedback",
        headers=headers_a,
        json={
            "scenario": "Should I attend the late dinner?",
            "prediction": "Decline to protect sleep routine",
            "chosen_action": "Declined",
            "reason": "Had an early lecture",
            "outcome": "Slept 8 hours",
            "correct": True,
        },
    )
    assert post_res.status_code == 201
    fb_data = post_res.json()
    assert fb_data["user_id"] == user_a["user_id"]

    list_a = client.get("/api/feedback", headers=headers_a)
    assert list_a.status_code == 200
    rows_a = list_a.json()
    assert len(rows_a) == 1
    assert rows_a[0]["scenario"] == "Should I attend the late dinner?"
    assert rows_a[0]["user_id"] == user_a["user_id"]

    list_b = client.get("/api/feedback", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json() == []
