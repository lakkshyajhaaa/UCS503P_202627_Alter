from datetime import datetime, timedelta, timezone
import os
from urllib.parse import parse_qs, urlparse

from code.src.cache import clear_all_caches
from code.src.database import SessionLocal
from code.src.ml_pipeline import _is_safe_artifact_path
from code.src.models import Memory, MemoryEmbedding, OAuthState, UserGoal
from scripts.migrate_006_phase6_final import run_phase6_migration


def test_security_headers_cors_and_artifact_path_safety(client):
    res = client.get("/api")
    assert res.status_code == 200
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

    # Disallowed arbitrary external CORS origin is not echoed back
    cors_res = client.options(
        "/api/overview",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert cors_res.headers.get("access-control-allow-origin") != "https://evil.example.com"
    assert cors_res.headers.get("access-control-allow-origin") != "*"

    # Model artifact path traversal protection
    assert _is_safe_artifact_path("/etc/passwd") is False
    assert _is_safe_artifact_path("C:\\Windows\\System32\\cmd.exe") is False


def test_persistent_oauth_state_survives_memory_cache_clear(client, db_session, monkeypatch):
    reg = client.post(
        "/api/register",
        json={"email": "oauth_persist@example.com", "password": "Password123!"},
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]

    start_res = client.get(
        "/api/auth/google",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert start_res.status_code == 200
    state_param = parse_qs(urlparse(start_res.json()["auth_url"]).query)["state"][0]

    # Wipe process-local TTLCache completely to verify DB persistence of OAuthState
    clear_all_caches()
    assert db_session.query(OAuthState).count() == 1

    class _MockResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data
            self.text = ""

        def json(self):
            return self._data

    monkeypatch.setattr(
        "code.src.calendar.httpx.post",
        lambda *a, **k: _MockResp(200, {"access_token": "acc-1", "refresh_token": "ref-1", "expires_in": 3600}),
    )
    monkeypatch.setattr(
        "code.src.calendar.httpx.get",
        lambda *a, **k: _MockResp(200, {"items": []}),
    )

    cb1 = client.get(f"/api/auth/google/callback?code=c1&state={state_param}", follow_redirects=False)
    assert cb1.status_code == 200
    # Second replay must fail even though row stays in DB with consumed_at set
    cb2 = client.get(f"/api/auth/google/callback?code=c1&state={state_param}", follow_redirects=False)
    assert cb2.status_code == 400


def test_end_to_end_complete_user_journey(client, db_session):
    # Blank password rejected cleanly
    bad_reg = client.post(
        "/api/register",
        json={"email": "e2e@example.com", "password": "      "},
    )
    assert bad_reg.status_code == 400

    # 1. Register & 2. Login
    reg = client.post(
        "/api/register",
        json={"email": "e2e@example.com", "password": "Password123!"},
    )
    assert reg.status_code == 201

    login = client.post(
        "/api/login",
        json={"email": "e2e@example.com", "password": "Password123!"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "e2e@example.com"
    assert me.json()["is_admin"] is False

    # 3. Dashboard overview returns real values (no hardcoded 84.2% or 3 active goals)
    ov0 = client.get("/api/overview", headers=headers).json()
    assert ov0["metrics"]["prediction_accuracy"] is None
    assert ov0["metrics"]["active_goals"] == 0
    assert ov0["metrics"]["total_memories"] == 671

    # Goals CRUD + user isolation
    g_res = client.post(
        "/api/goals",
        json={"title": "Finish OS preparation", "category": "Academic"},
        headers=headers,
    )
    assert g_res.status_code == 201
    goal_id = g_res.json()["id"]
    g_upd = client.patch(
        f"/api/goals/{goal_id}",
        json={"progress_pct": 50},
        headers=headers,
    )
    assert g_upd.status_code == 200
    assert g_upd.json()["progress_pct"] == 50

    ov1 = client.get("/api/overview", headers=headers).json()
    assert ov1["metrics"]["active_goals"] == 1

    # Private memory creation + baseline protection + 4. Semantic search
    pm = client.post(
        "/api/memories",
        json={"memory_type": "semantic", "content": "I prefer studying OS in quiet morning library blocks.", "category": "Academic"},
        headers=headers,
    )
    assert pm.status_code == 201
    priv_id = pm.json()["id"]

    # Shared baseline memory cannot be modified or deleted by user
    baseline_mem = db_session.query(Memory).filter(Memory.id != priv_id).first()
    assert client.delete(f"/api/memories/{baseline_mem.id}", headers=headers).status_code == 403

    search = client.get("/api/memories/search?q=quiet+morning+study&limit=5", headers=headers)
    assert search.status_code == 200
    assert search.json()["count"] >= 1

    # Knowledge graph & timeline reflect real data
    kg = client.get("/api/knowledge/graph", headers=headers)
    assert kg.status_code == 200
    assert any(n["kind"] == "goal" and n["label"] == "Finish OS preparation" for n in kg.json()["nodes"])

    tl = client.get("/api/timeline", headers=headers)
    assert tl.status_code == 200
    assert tl.json()["count"] >= 1

    # 5 & 6. Simulate decision & inspect explanation
    sim = client.post(
        "/api/simulate",
        json={"scenario": "Should I study OS tomorrow morning before noon?"},
        headers=headers,
    )
    assert sim.status_code == 200
    sim_data = sim.json()
    pred_id = sim_data["prediction_id"]
    assert sim_data["explanation"]

    # 7. Submit feedback + 8. Verify outcome + 9. Preferences
    fb = client.post(
        "/api/feedback",
        json={
            "prediction_id": pred_id,
            "scenario": "Should I study OS tomorrow morning before noon?",
            "prediction": sim_data["prediction"],
            "chosen_action": "Studied OS 2 hours in library",
            "correct": True,
            "actual_label": 1,
        },
        headers=headers,
    )
    assert fb.status_code == 201
    prof = client.get("/api/profile", headers=headers)
    assert prof.status_code == 200
    assert prof.json()["positive_feedback_count"] == 1
    assert prof.json()["verified_outcome_count"] == 1

    # 10. Generate daily plan + 11. Respond to recommendation + 12. Reminders
    plan = client.post("/api/proactive/daily-plan/generate", json={"timezone": "UTC"}, headers=headers)
    assert plan.status_code == 200
    recs = plan.json().get("recommendations", [])
    if recs:
        rec_id = recs[0]["id"]
        resp = client.post(
            f"/api/proactive/recommendations/{rec_id}/respond",
            json={"action": "accept"},
            headers=headers,
        )
        assert resp.status_code == 200

    rem = client.get("/api/reminders", headers=headers)
    assert rem.status_code == 200
    assert "reminders" in rem.json()

    # 13. Inspect ML evaluation & insights summary
    ev = client.get("/api/ml/evaluation", headers=headers)
    assert ev.status_code == 200
    assert ev.json()["readiness"]["user_feedback_learning"]["status"] == "disabled_insufficient_data"

    ins = client.get("/api/insights/summary", headers=headers)
    assert ins.status_code == 200
    assert ins.json()["episodic_total"] == 663

    # 14. Calendar disconnected fallback works cleanly
    cal_st = client.get("/api/calendar/status", headers=headers)
    assert cal_st.status_code == 200
    assert cal_st.json()["connected"] is False

    # Data export + private reset preserves 671 baseline memories
    exp = client.get("/api/account/export", headers=headers)
    assert exp.status_code == 200
    assert len(exp.json()["private_memories"]) == 1
    assert len(exp.json()["goals"]) == 1

    clr = client.post("/api/account/clear-private-data", json={"confirm": True}, headers=headers)
    assert clr.status_code == 200
    assert clr.json()["deleted_private_memories"] == 1
    assert db_session.query(UserGoal).filter(UserGoal.id == goal_id).first() is None

    # 15. Logout endpoint
    out = client.post("/api/logout", headers=headers)
    assert out.status_code == 200
    assert out.json()["status"] == "logged_out"


def test_phase6_frontend_pages_and_db_preservation(client):
    paths = [
        "/index.html",
        "/auth/sign-in/index.html",
        "/auth/sign-up/index.html",
        "/onboarding/index.html",
        "/app/app-common.js",
        "/app/overview/index.html",
        "/app/decisions/simulate-decision/index.html",
        "/app/decisions/past-predictions/index.html",
        "/app/decisions/prediction-accuracy/index.html",
        "/app/ask-twin/index.html",
        "/app/goals/active-goals/index.html",
        "/app/goals/create-goal/index.html",
        "/app/goals/goal-progress/index.html",
        "/app/goals/goal-history/index.html",
        "/app/knowledge/knowledge-graph/index.html",
        "/app/knowledge/connections/index.html",
        "/app/knowledge/topics/index.html",
        "/app/timeline/index.html",
        "/app/memory/all-memories/index.html",
        "/app/memory/add-memory/index.html",
        "/app/memory/semantic/index.html",
        "/app/memory/episodic/index.html",
        "/app/memory/behavioral/index.html",
        "/app/insights/preferences/index.html",
        "/app/insights/behavioral-patterns/index.html",
        "/app/insights/productivity/index.html",
        "/app/settings/account/index.html",
        "/app/settings/profile/index.html",
        "/app/settings/data/index.html",
    ]
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, f"Failed {path}: {r.status_code}"
        lower = r.text.lower()
        assert "will be rendered here" not in lower
        assert "this page is under construction" not in lower
        if path == "/auth/sign-in/index.html":
            assert "demo@alter.com" not in lower
            assert "/api/login" in r.text

    res = run_phase6_migration(create_backup=False)
    assert res["created_tables"] == []

    db = SessionLocal()
    try:
        assert db.query(Memory).count() == 671
        assert (
            db.query(MemoryEmbedding)
            .filter(MemoryEmbedding.model_name == "sentence-transformers/all-MiniLM-L6-v2")
            .count()
            == 671
        )
    finally:
        db.close()
