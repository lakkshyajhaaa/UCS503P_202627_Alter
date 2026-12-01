from datetime import datetime, timedelta
import shutil
import sqlite3
from sqlalchemy import create_engine, inspect
from code.src.features import extract_pre_prediction_features
from code.src.ml_pipeline import (
    rollback_active_model,
    train_episodic_baseline,
    train_feedback_model,
)
from code.src.models import Feedback, Memory, MemoryEmbedding, MemoryType, ModelRegistry
from code.src.retrieval import create_user_memory
from scripts.migrate_001_phase1_tables import run_migration
from scripts.migrate_002_phase2_semantic_memory import run_phase2_migration
from scripts.migrate_003_phase3_learning import run_phase3_migration


def _register(client, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    return res.json()


def test_feature_extraction_prevents_temporal_data_leakage():
    t_now = datetime(2026, 10, 15, 18, 0)
    events = [
        {"timestamp": datetime(2026, 10, 14, 18, 0), "category": "Academic", "completed": 1},
        {"timestamp": datetime(2026, 10, 15, 10, 0), "category": "Academic", "completed": 1},
        # Exact target time or future events MUST be excluded
        {"timestamp": t_now, "category": "Academic", "completed": 0},
        {"timestamp": datetime(2026, 10, 16, 18, 0), "category": "Academic", "completed": 0},
    ]
    feats = extract_pre_prediction_features(
        scenario="Evening OS study session",
        target_dt=t_now,
        category="Academic",
        duration_min=90.0,
        prior_events=events,
        calendar_events=[
            {"start": "2026-10-15T18:30:00Z", "end": "2026-10-15T19:30:00Z"}
        ],
    )
    assert feats["historical_completion_rate"] == 1.0
    assert feats["category_completion_rate"] == 1.0
    assert feats["calendar_conflict_count"] == 1.0
    assert feats["hour_of_day"] == 18.0


def test_feedback_deduplication_contradiction_and_outcome_tracking(client):
    user = _register(client, "p3fb@example.com")
    other = _register(client, "p3other@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}
    other_headers = {"Authorization": f"Bearer {other['access_token']}"}

    sim = client.post(
        "/api/simulate",
        headers=headers,
        json={"scenario": "Should I study OS tonight at 20:00?"},
    )
    assert sim.status_code == 200
    pred_id = sim.json()["prediction_id"]
    assert pred_id is not None

    # Other user cannot record outcome or access this prediction history
    assert (
        client.post(
            f"/api/predictions/{pred_id}/outcome",
            headers=other_headers,
            json={"actual_outcome": "Spoofed", "actual_label": 0},
        ).status_code
        == 404
    )
    assert client.get("/api/predictions/history", headers=other_headers).json() == []

    # First feedback links to prediction_id
    fb1 = client.post(
        "/api/feedback",
        headers=headers,
        json={
            "scenario": "Should I study OS tonight at 20:00?",
            "prediction": sim.json()["prediction"],
            "chosen_action": "Completed OS study block",
            "outcome": "Finished 2 chapters",
            "correct": True,
            "prediction_id": pred_id,
        },
    )
    assert fb1.status_code == 201
    assert fb1.json()["profile_updated"] is True

    # Duplicate submission for same prediction_id must be rejected with 409
    dup = client.post(
        "/api/feedback",
        headers=headers,
        json={
            "scenario": "Should I study OS tonight at 20:00?",
            "prediction": sim.json()["prediction"],
            "chosen_action": "Completed OS study block",
            "correct": True,
            "prediction_id": pred_id,
        },
    )
    assert dup.status_code == 409

    # Contradictory feedback on same topic is detected and flagged
    contra = client.post(
        "/api/feedback",
        headers=headers,
        json={
            "scenario": "Should I study OS tonight at 20:00?",
            "prediction": sim.json()["prediction"],
            "chosen_action": "Skipped study entirely",
            "correct": False,
        },
    )
    assert contra.status_code == 201
    assert contra.json()["contradiction_detected"] is True

    # Profile reflects verified feedback & contradictions (isolated from other user)
    prof = client.get("/api/profile", headers=headers).json()
    assert prof["positive_feedback_count"] == 1
    assert prof["negative_feedback_count"] == 1
    assert prof["profile_summary"]["contradiction_events"] >= 1

    prof_other = client.get("/api/profile", headers=other_headers).json()
    assert prof_other["positive_feedback_count"] == 0
    assert prof_other["verified_outcome_count"] == 0


def test_unverified_predictions_do_not_become_confirmed_profile_behavior(client):
    user = _register(client, "unverified@example.com")
    headers = {"Authorization": f"Bearer {user['access_token']}"}

    # Run 3 simulations WITHOUT verifying outcomes or submitting feedback
    for s in [
        "Should I study OS?",
        "Should I attend evening dinner?",
        "Should I take freelance work?",
    ]:
        assert client.post("/api/simulate", headers=headers, json={"scenario": s}).status_code == 200

    prof = client.get("/api/profile", headers=headers).json()
    assert prof["verified_outcome_count"] == 0
    assert prof["avg_completion_rate"] == 0.0
    assert prof["learned_preferences"] == []


def test_insufficient_feedback_data_keeps_feedback_model_disabled(client, db_session):
    res = train_feedback_model(db_session)
    assert res["status"] == "disabled_insufficient_data"
    assert res["trained"] is False
    assert res["samples_available"] == 0

    status_res = client.get("/api/ml/status").json()
    assert status_res["user_feedback_learning"]["status"] == "disabled_insufficient_data"
    assert status_res["user_feedback_learning"]["ready_for_training"] is False


def test_episodic_baseline_training_evaluation_promotion_and_rollback(
    client, db_session, monkeypatch
):
    admin = _register(client, "admin@example.com")
    non_admin = _register(client, "member@example.com")
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", ["admin@example.com"])

    # Protected administrative endpoints
    assert client.post("/api/ml/train", json={"target": "episodic"}).status_code == 401
    assert (
        client.post(
            "/api/ml/train",
            headers={"Authorization": f"Bearer {non_admin['access_token']}"},
            json={"target": "episodic"},
        ).status_code
        == 403
    )

    # Heuristic-only before any active model
    pre_sim = client.post(
        "/api/simulate",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"scenario": "Should I study OS tonight?"},
    )
    assert pre_sim.status_code == 200
    assert pre_sim.json()["confidence_source"] == "heuristic_only"
    assert pre_sim.json()["model_probability"] is None

    # Train episodic Logistic Regression baseline
    train_res = client.post(
        "/api/ml/train",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"target": "episodic", "calibrate": True},
    )
    assert train_res.status_code == 200
    t_data = train_res.json()
    assert t_data["status"] == "trained"
    assert t_data["promoted"] is True
    assert t_data["training_samples"] + t_data["validation_samples"] == 663
    assert "f1_score" in t_data["metrics"]
    assert "confusion_matrix" in t_data["metrics"]
    assert "baseline_accuracy" in t_data["metrics"]
    v1 = t_data["version"]

    # Hybrid prediction now reports BOTH heuristic score AND model probability separately
    hybrid_sim = client.post(
        "/api/simulate",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"scenario": "Should I study OS tonight?"},
    )
    assert hybrid_sim.status_code == 200
    h_data = hybrid_sim.json()
    assert h_data["confidence_source"] == "hybrid_ml_and_heuristic"
    assert h_data["model_version"] == v1
    assert h_data["model_probability"] is not None
    assert h_data["heuristic_confidence"] is not None

    # Promotion gate prevents weaker model from replacing better active model
    row_v1 = db_session.query(ModelRegistry).filter(ModelRegistry.version == v1).first()
    row_v1.metrics = {**row_v1.metrics, "f1_score": 0.9999}
    db_session.commit()

    second_train = train_episodic_baseline(db_session, force_promote=False)
    assert second_train["promoted"] is False
    v2 = second_train["version"]

    # Rollback endpoint restores a specific registered version cleanly
    rb = rollback_active_model(v2, db_session)
    assert rb["active_version"] == v2
    rb_back = client.post(
        "/api/ml/rollback",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"version": v1},
    )
    assert rb_back.status_code == 200
    assert rb_back.json()["active_version"] == v1


def test_private_memories_not_exposed_via_legacy_or_unauth_endpoints(client, db_session):
    user = _register(client, "priv@example.com")
    create_user_memory(
        db_session,
        user_id=user["user_id"],
        memory_type=MemoryType.SEMANTIC,
        content="SECRET_USER_FACT: Private medical appointment on Friday.",
        is_inferred=False,
        confidence=1.0,
    )

    # Legacy unauthenticated endpoints must NEVER return private memories
    legacy_sem = client.get("/memories/semantic?limit=100").json()
    assert not any("SECRET_USER_FACT" in m["content"] for m in legacy_sem)

    api_sem = client.get("/api/memories/semantic?limit=100").json()
    assert not any("SECRET_USER_FACT" in m["content"] for m in api_sem)

    overview = client.get("/overview").json()
    assert overview["metrics"]["total_memories"] == 671

    # Owner CAN access their own private memory
    owner_sem = client.get(
        "/api/memories/semantic?limit=100",
        headers={"Authorization": f"Bearer {user['access_token']}"},
    ).json()
    assert any("SECRET_USER_FACT" in m["content"] for m in owner_sem)


def test_phase3_migration_idempotent_and_preserves_671_memories_and_embeddings(
    tmp_path, prod_db_path
):
    temp_db = tmp_path / "p3_mig.sqlite"
    backup_dir = tmp_path / "backups"
    shutil.copyfile(prod_db_path, temp_db)

    test_engine = create_engine(
        f"sqlite:///{temp_db}", connect_args={"check_same_thread": False}
    )
    run_migration(target_engine=test_engine)
    run_phase2_migration(target_engine=test_engine, create_backup=False)

    first = run_phase3_migration(
        target_engine=test_engine,
        create_backup=True,
        backup_dir=str(backup_dir),
    )
    assert first["memories_count"] == 671
    assert first["embeddings_count"] == 671
    assert {"user_profiles", "user_preferences", "prediction_records", "model_registry"}.issubset(
        set(first["existing_tables_after"])
    )

    second = run_phase3_migration(target_engine=test_engine, create_backup=False)
    assert second["created_tables"] == []
    assert second["added_feedback_columns"] == []
    assert second["memories_count"] == 671
    assert second["embeddings_count"] == 671


def test_phase3_frontend_pages_accessible(client):
    for path in [
        "/app/decisions/simulate-decision/index.html",
        "/app/decisions/past-predictions/index.html",
        "/app/decisions/prediction-accuracy/index.html",
        "/app/insights/preferences/index.html",
        "/app/insights/behavioral-patterns/index.html",
        "/app/settings/account/index.html",
    ]:
        res = client.get(path)
        assert res.status_code == 200
