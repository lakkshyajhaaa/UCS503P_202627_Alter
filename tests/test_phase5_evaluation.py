import numpy as np

from code.src.database import SessionLocal
from code.src.embeddings import encode_texts
from code.src.evaluation import (
    build_chronological_feature_dataset,
    run_dataset_quality_audit,
    run_phase5_evaluation,
)
from code.src.models import EvaluationRun, Memory, MemoryEmbedding, MemoryType


def _register_and_login(client, email: str):
    r = client.post(
        "/api/register",
        json={"email": email, "password": "Password123!"},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"]


def _fake_encode_query(text: str):
    tl = (text or "").lower()
    v = [0.0] * 384
    if any(w in tl for w in ("study", "exam", "os", "dbms", "academic", "complete")):
        v[0] = 0.92
        v[1] = 0.25
    elif any(w in tl for w in ("dinner", "social", "evening")):
        v[2] = 0.90
    elif any(w in tl for w in ("quantum", "astrophysics", "relocate", "job offer")):
        v[350] = 1.0  # orthogonal to schedule memories
    else:
        v[10] = 0.85
    arr = np.array(v, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return (arr / (norm if norm > 0 else 1.0)).tolist(), "sentence-transformers/all-MiniLM-L6-v2", False


def test_dataset_quality_audit_reports_real_counts_and_shortcuts():
    db = SessionLocal()
    try:
        audit = run_dataset_quality_audit(db)
        assert audit["total_memories"] == 671
        assert audit["episodic_records"] == 663
        assert audit["verified_user_outcomes"] == 0
        assert audit["duplicate_records"]["duplicate_exact_contents"] == 0
        assert set(audit["uniform_label_categories"]) >= {"Routine", "Travel", "Break"}
        assert audit["uniform_category_rows"] == 376
        assert audit["flexible_subset"]["rows"] == 287
        assert len(audit["feature_correlations"]) == 20
        assert audit["leakage_checks"]["chronological_ordering_enforced"] is True
        assert "89.16%" in audit["accuracy_inflation_diagnosis"]
    finally:
        db.close()


def test_chronological_split_has_no_overlap_or_future_leakage():
    db = SessionLocal()
    try:
        bundle = build_chronological_feature_dataset(db)
        ds = bundle["dataset"]
        train_end = bundle["train_end"]
        val_end = bundle["val_end"]
        assert len(ds) == 663
        assert len(bundle["X_train"]) + len(bundle["X_val"]) + len(bundle["X_test"]) == 663

        train_max_ts = max(r["timestamp"] for r in ds[:train_end])
        val_min_ts = min(r["timestamp"] for r in ds[train_end:val_end])
        val_max_ts = max(r["timestamp"] for r in ds[train_end:val_end])
        test_min_ts = min(r["timestamp"] for r in ds[val_end:])

        assert train_max_ts <= val_min_ts
        assert val_max_ts <= test_min_ts
    finally:
        db.close()


_cached_benchmark_result = None


def _get_shared_benchmark():
    global _cached_benchmark_result
    if _cached_benchmark_result is None:
        db = SessionLocal()
        try:
            _cached_benchmark_result = run_phase5_evaluation(db, promote_best=False)
        finally:
            db.close()
    return _cached_benchmark_result


def test_controlled_five_model_comparison_metrics_and_selection():
    result = _get_shared_benchmark()
    names = [r["model_name"] for r in result["comparison_results"]]
    assert names == [
        "majority_baseline",
        "logistic_regression",
        "random_forest",
        "gradient_boosting",
        "hist_gradient_boosting",
    ]
    assert result["best_model_name"] != "majority_baseline"
    assert result["is_personalized"] is False
    for report in result["comparison_results"]:
        for split_key in ("validation", "test"):
            m = report[split_key]
            for metric_key in (
                "accuracy",
                "balanced_accuracy",
                "precision",
                "recall",
                "f1_score",
                "roc_auc",
                "pr_auc",
                "brier_score",
                "confusion_matrix",
                "train_time_ms",
                "inference_time_ms",
            ):
                assert metric_key in m
            assert 0.0 <= m["accuracy"] <= 1.0
            assert 0.0 <= m["balanced_accuracy"] <= 1.0
            assert 0.0 <= m["brier_score"] <= 1.0
            assert len(m["confusion_matrix"]) == 2
            assert len(m["confusion_matrix"][0]) == 2


def test_feature_importance_and_ablation_show_category_dependency():
    result = _get_shared_benchmark()
    assert len(result["permutation_importance"]) == 20
    assert len(result["logistic_regression_coefficients"]) == 20
    ablation_map = {a["ablation_group"]: a for a in result["ablation_results"]}
    assert set(ablation_map.keys()) == {
        "all_features",
        "without_category_features",
        "without_historical_behavior",
        "without_semantic_features",
        "without_calendar_features",
    }
    assert ablation_map["all_features"]["kept_feature_count"] == 20
    assert ablation_map["without_category_features"]["kept_feature_count"] == 14
    # Removing category shortcuts reduces predictive accuracy on synthetic data
    assert (
        ablation_map["without_category_features"]["validation"]["accuracy"]
        <= ablation_map["all_features"]["validation"]["accuracy"]
    )


def test_admin_gating_model_registry_promotion_and_rollback(client, monkeypatch):
    admin_email = "admin_p5@alter.local"
    non_admin_email = "user_p5@alter.local"

    # Denied when ADMIN_EMAILS unset
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", [])
    user_token = _register_and_login(client, non_admin_email)
    denied = client.post(
        "/api/ml/evaluate",
        json={"promote_best": True},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert denied.status_code == 403

    # Allowed for configured admin
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", [admin_email])
    admin_token = _register_and_login(client, admin_email)

    eval_res = client.post(
        "/api/ml/evaluate",
        json={"promote_best": True},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert eval_res.status_code == 200, eval_res.text
    eval_data = eval_res.json()
    promo1 = eval_data["promotion_result"]
    assert promo1 is not None
    assert promo1["promoted"] is True
    assert promo1["is_personalized"] is False
    assert promo1["dataset_version"] == eval_data["dataset_version"]
    assert len(promo1["limitations"]) >= 3

    # Also train legacy episodic LR baseline (force_promote=True so we have two versions to rollback between)
    lr_res = client.post(
        "/api/ml/train",
        json={"target": "episodic", "force_promote": True},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert lr_res.status_code == 200
    v2 = lr_res.json()["version"]

    models_res = client.get(
        "/api/ml/models",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert models_res.status_code == 200
    versions = {m["version"]: m for m in models_res.json()}
    assert promo1["version"] in versions
    assert v2 in versions
    assert versions[v2]["is_active"] is True
    assert versions[promo1["version"]]["is_active"] is False

    # Rollback to Phase 5 best version
    rb_res = client.post(
        "/api/ml/rollback",
        json={"version": promo1["version"]},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert rb_res.status_code == 200
    assert rb_res.json()["active_version"] == promo1["version"]
    assert rb_res.json()["is_personalized"] is False


def test_personalized_training_disabled_until_sufficient_real_outcomes(client, monkeypatch):
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", ["admin_fb@alter.local"])
    res = client.get("/api/ml/evaluation")
    assert res.status_code == 200
    fb = res.json()["readiness"]["user_feedback_learning"]
    assert fb["usable_training_samples"] == 0
    assert fb["status"] == "disabled_insufficient_data"
    assert "initial readiness threshold" in fb["threshold_note"]

    admin_token = _register_and_login(client, "admin_fb@alter.local")
    fb_train = client.post(
        "/api/ml/train",
        json={"target": "feedback"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert fb_train.status_code == 200
    assert fb_train.json()["status"] == "disabled_insufficient_data"
    assert fb_train.json()["trained"] is False


def test_hybrid_prediction_objective_gating_and_uncertainty(client, monkeypatch):
    monkeypatch.setattr("code.src.auth_routes.ADMIN_EMAILS", ["admin_pred@alter.local"])

    admin_token = _register_and_login(client, "admin_pred@alter.local")
    ev = client.post(
        "/api/ml/evaluate",
        json={"promote_best": True},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert ev.status_code == 200

    # 1. Matching activity-completion objective uses active synthetic ML model cleanly
    act_res = client.post(
        "/api/simulate",
        json={"scenario": "Will I complete my evening OS study session tonight?"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert act_res.status_code == 200
    act_data = act_res.json()
    assert act_data["model_probability"] is not None
    assert act_data["uncertainty"]["objective_matches_ml"] is True
    assert act_data["uncertainty"]["ml_applicability"] == "applied_activity_completion"
    assert act_data["uncertainty"]["is_synthetic_model"] is True
    assert act_data["confidence_breakdown"]["heuristic_score"] == act_data["heuristic_confidence"]
    assert act_data["confidence_breakdown"]["model_probability_pct"] == act_data["model_probability"]

    # 2. Mismatched open-ended decision withholds synthetic completion probability & detects uncertainty
    open_res = client.post(
        "/api/simulate",
        json={"scenario": "Should I accept a job offer and relocate to another city?"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert open_res.status_code == 200
    open_data = open_res.json()
    assert open_data["model_probability"] is None
    assert open_data["model_version"] is None
    assert open_data["uncertainty"]["objective_matches_ml"] is False
    assert open_data["uncertainty"]["ml_applicability"] == "withheld_objective_mismatch"
    assert open_data["uncertainty"]["unseen_category"] is True
    assert open_data["uncertainty"]["low_confidence"] is True
    assert open_data["uncertainty"]["abstained"] is True
    assert "withheld" in open_data["uncertainty"]["ml_withheld_reason"].lower()

    # 3. Unseen category explicitly provided in context triggers unseen_category + low_confidence warning
    unseen_res = client.post(
        "/api/simulate",
        json={
            "scenario": "Should I review my monthly portfolio spreadsheet tonight?",
            "context": {"category": "Finance", "prediction_objective": "activity_completion"},
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert unseen_res.status_code == 200
    unseen_data = unseen_res.json()
    assert unseen_data["uncertainty"]["unseen_category"] is True
    assert unseen_data["uncertainty"]["low_confidence"] is True


def test_phase5_ui_and_database_preservation(client):
    ui_res = client.get("/app/decisions/prediction-accuracy/index.html")
    assert ui_res.status_code == 200
    assert "/api/ml/evaluation" in ui_res.text
    assert "/api/ml/evaluate" in ui_res.text

    db = SessionLocal()
    try:
        assert db.query(Memory).count() == 671
        assert (
            db.query(MemoryEmbedding)
            .filter(MemoryEmbedding.model_name == "sentence-transformers/all-MiniLM-L6-v2")
            .count()
            == 671
        )
        assert db.query(EvaluationRun).count() == 0
    finally:
        db.close()
