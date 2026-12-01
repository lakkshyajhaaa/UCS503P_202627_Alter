from datetime import datetime
import shutil
from sqlalchemy import create_engine
from code.src.cache import set_cached_events
from code.src.calendar import analyze_calendar_schedule, store_user_tokens
from code.src.models import ProactiveRecommendation, ProactiveReminder
from code.src.reminders import (
    get_scheduler_status,
    start_reminder_scheduler,
    stop_reminder_scheduler,
    sync_reminders_for_user,
)
from scripts.migrate_001_phase1_tables import run_migration
from scripts.migrate_002_phase2_semantic_memory import run_phase2_migration
from scripts.migrate_003_phase3_learning import run_phase3_migration
from scripts.migrate_004_phase4_proactive import run_phase4_migration


class _MockResponse:
    def __init__(self, status_code: int, json_data: dict, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def json(self):
        return self._json_data


def _register(client, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    return res.json()


def test_admin_endpoints_deny_by_default_when_admin_emails_unset(client, monkeypatch):
    user = _register(client, "nonadmin@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", [])

    assert client.post("/api/ml/train", headers=headers, json={"target": "episodic"}).status_code == 403
    assert client.get("/api/ml/models", headers=headers).status_code == 403
    assert client.post("/api/ml/rollback", headers=headers, json={"version": "v1"}).status_code == 403
    assert client.post("/api/embeddings/backfill", headers=headers).status_code == 403


def test_calendar_intelligence_free_time_conflicts_and_timezone(client, db_session):
    user = _register(client, "calintel@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    store_user_tokens(
        user["user_id"],
        {"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 3600},
        db_session,
    )

    # Seed UTC events that overlap on 2026-12-05
    set_cached_events(
        user["user_id"],
        [
            {
                "id": "e1",
                "summary": "DBMS Lecture",
                "start": "2026-12-05T09:00:00Z",
                "end": "2026-12-05T11:00:00Z",
            },
            {
                "id": "e2",
                "summary": "Team Sync",
                "start": "2026-12-05T10:30:00Z",
                "end": "2026-12-05T11:30:00Z",
            },
        ],
    )

    intel_utc = client.get(
        "/api/calendar/intelligence?date=2026-12-05&timezone=UTC",
        headers=headers,
    )
    assert intel_utc.status_code == 200
    u_data = intel_utc.json()
    assert len(u_data["conflicts"]) == 1
    assert u_data["conflicts"][0]["overlap_minutes"] == 30
    assert len(u_data["reschedule_suggestions"]) == 1
    assert len(u_data["free_slots"]) >= 1

    # Verify timezone conversion to Asia/Kolkata (+05:30 -> 09:00Z becomes 14:30+05:30)
    intel_ist = client.get(
        "/api/calendar/intelligence?date=2026-12-05&timezone=Asia/Kolkata",
        headers=headers,
    )
    assert intel_ist.status_code == 200
    assert "14:30:00+05:30" in intel_ist.json()["upcoming_events"][0]["start"]

    # Invalid timezone cleanly rejected
    bad_tz = client.get(
        "/api/calendar/intelligence?timezone=Mars/Olympus",
        headers=headers,
    )
    assert bad_tz.status_code == 400


def test_daily_plan_non_overlapping_and_works_without_google_credentials(client, monkeypatch):
    user = _register(client, "planner@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    monkeypatch.setattr("code.src.calendar.GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr("code.src.calendar.GOOGLE_CLIENT_SECRET", "")

    # Missing Google credentials must NOT break local daily planning
    plan_res = client.post(
        "/api/proactive/daily-plan/generate",
        headers=headers,
        json={"plan_date": "2026-12-06", "timezone": "UTC", "travel_buffer_min": 15},
    )
    assert plan_res.status_code == 200
    plan = plan_res.json()
    assert plan["summary"]["calendar_connected"] is False
    items = plan["plan_items"]
    assert len(items) >= 2

    # Ensure zero overlapping scheduled items
    for i in range(len(items) - 1):
        end_cur = datetime.fromisoformat(items[i]["end"])
        start_next = datetime.fromisoformat(items[i + 1]["start"])
        assert end_cur <= start_next

    # Explainability fields present on every recommendation
    for rec in plan["recommendations"]:
        assert rec["suggested_action"]
        assert rec["reason"]
        assert rec["priority"] in {"high", "medium", "low"}
        assert rec["estimated_duration_min"] > 0
        assert rec["confidence_source"] in {"heuristic_only", "hybrid_ml_and_heuristic"}


def test_recommendation_response_learning_and_calendar_confirmation_with_dedup(
    client, db_session, monkeypatch
):
    user = _register(client, "recuser@example.com")
    other = _register(client, "otheruser@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    other_headers = {"Authorization": f"Bearer {other['access_token']}"}

    store_user_tokens(
        user["user_id"],
        {"access_token": "tok-rec", "refresh_token": "ref-rec", "expires_in": 3600},
        db_session,
    )
    set_cached_events(user["user_id"], [])

    rec_res = client.get(
        "/api/proactive/recommendations?date=2026-12-07&timezone=UTC",
        headers=headers,
    )
    assert rec_res.status_code == 200
    recs = rec_res.json()["recommendations"]
    assert len(recs) >= 1
    target_rec = next(r for r in recs if r["suggested_start"])
    rec_id = target_rec["id"]

    # User isolation: other user cannot respond or schedule this recommendation
    assert (
        client.post(
            f"/api/proactive/recommendations/{rec_id}/respond",
            headers=other_headers,
            json={"action": "accept"},
        ).status_code
        == 404
    )

    # Accepting does NOT mark outcome_verified
    acc = client.post(
        f"/api/proactive/recommendations/{rec_id}/respond",
        headers=headers,
        json={"action": "accept", "reason": "Fits my afternoon"},
    )
    assert acc.status_code == 200
    assert acc.json()["status"] == "accepted"
    assert acc.json()["outcome_verified"] is False

    # Unconfirmed push to calendar must be rejected with 400
    unconf = client.post(
        f"/api/proactive/recommendations/{rec_id}/schedule-calendar",
        headers=headers,
        json={"confirmed": False},
    )
    assert unconf.status_code == 400

    # Confirmed push creates Google Calendar event
    monkeypatch.setattr(
        "code.src.calendar.httpx.post",
        lambda *args, **kwargs: _MockResponse(
            201,
            {
                "id": "gcal-evt-99",
                "summary": target_rec["title"],
                "start": {"dateTime": target_rec["suggested_start"]},
                "end": {"dateTime": target_rec["suggested_end"]},
            },
        ),
    )
    sched = client.post(
        f"/api/proactive/recommendations/{rec_id}/schedule-calendar",
        headers=headers,
        json={"confirmed": True},
    )
    assert sched.status_code == 200
    assert sched.json()["event"]["id"] == "gcal-evt-99"

    # Duplicate calendar creation prevented when cached event already exists
    set_cached_events(
        user["user_id"],
        [
            {
                "id": "gcal-evt-99",
                "summary": target_rec["title"],
                "start": target_rec["suggested_start"],
                "end": target_rec["suggested_end"],
            }
        ],
    )
    dup_cal = client.post(
        "/api/calendar/events",
        headers=headers,
        json={
            "summary": target_rec["title"],
            "start_time": target_rec["suggested_start"],
            "end_time": target_rec["suggested_end"],
            "confirmed": True,
        },
    )
    assert dup_cal.status_code == 409

    # Recording actual completion updates profile & verified outcome
    out_res = client.post(
        f"/api/proactive/recommendations/{rec_id}/outcome",
        headers=headers,
        json={"completed": True, "notes": "Completed full block"},
    )
    assert out_res.status_code == 200
    assert out_res.json()["recommendation"]["outcome_verified"] is True
    assert out_res.json()["profile_updated"] is True


def test_reminders_persistence_deduplication_isolation_and_scheduler(
    client, db_session, monkeypatch
):
    # Protected from unauthenticated access
    assert client.get("/api/reminders").status_code == 401
    assert client.get("/api/proactive/recommendations").status_code == 401
    assert client.get("/api/proactive/daily-plan").status_code == 401
    assert client.get("/api/calendar/intelligence").status_code == 401

    user_a = _register(client, "rema@example.com")
    user_b = _register(client, "remb@example.com")
    headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    client.get("/api/proactive/recommendations?date=2026-12-08", headers=headers_a)
    r1 = client.get("/api/reminders?refresh=true", headers=headers_a).json()["reminders"]
    count_first = len(r1)
    assert count_first >= 1

    # Syncing again must NOT duplicate persistent reminders
    r2 = sync_reminders_for_user(user_a["user_id"], db_session)
    assert len(r2) == count_first

    # User B must not see User A's reminders
    b_rems = client.get("/api/reminders?refresh=false", headers=headers_b).json()["reminders"]
    assert b_rems == []
    assert (
        client.post(
            f"/api/reminders/{r1[0]['id']}/acknowledge", headers=headers_b
        ).status_code
        == 404
    )

    ack = client.post(f"/api/reminders/{r1[0]['id']}/acknowledge", headers=headers_a)
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"

    # Scheduler reports inactive when disabled/stopped and blocks duplicate starts
    assert get_scheduler_status()["scheduler_running"] is False
    monkeypatch.setattr("code.src.reminders.DISABLE_BACKGROUND_SCHEDULER", False)
    try:
        assert start_reminder_scheduler() is True
        assert start_reminder_scheduler() is False  # duplicate prevented
        assert get_scheduler_status()["scheduler_running"] is True
    finally:
        stop_reminder_scheduler()
    assert get_scheduler_status()["scheduler_running"] is False


def test_phase4_migration_idempotent_and_frontend_pages(tmp_path, prod_db_path, client):
    temp_db = tmp_path / "p4_mig.sqlite"
    backup_dir = tmp_path / "backups"
    shutil.copyfile(prod_db_path, temp_db)

    test_engine = create_engine(
        f"sqlite:///{temp_db}", connect_args={"check_same_thread": False}
    )
    run_migration(target_engine=test_engine)
    run_phase2_migration(target_engine=test_engine, create_backup=False)
    run_phase3_migration(target_engine=test_engine, create_backup=False)

    first = run_phase4_migration(
        target_engine=test_engine, create_backup=True, backup_dir=str(backup_dir)
    )
    assert first["memories_count"] == 671
    assert first["embeddings_count"] == 671
    assert {"proactive_recommendations", "daily_plans", "proactive_reminders"}.issubset(
        set(first["existing_tables_after"])
    )

    second = run_phase4_migration(target_engine=test_engine, create_backup=False)
    assert second["created_tables"] == []
    assert second["memories_count"] == 671
    assert second["embeddings_count"] == 671

    for path in [
        "/app/adaptive-routine/todays-plan/index.html",
        "/app/adaptive-routine/recommendations/index.html",
        "/app/adaptive-routine/schedule/index.html",
        "/app/overview/index.html",
    ]:
        assert client.get(path).status_code == 200
