from datetime import datetime, timezone
import os
import pickle
from threading import Lock
from typing import Any, Dict, List, Optional
import numpy as np
from sklearn.calibration import CalibratedClassifierCV
from sklearn.dummy import DummyClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sqlalchemy.orm import Session

if __package__:
    from .config import (
        MIN_EPISODIC_TRAINING_SAMPLES,
        MIN_FEEDBACK_TRAINING_SAMPLES,
        MODEL_ARTIFACTS_DIR,
    )
    from .features import (
        FEATURE_NAMES,
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
        vectorize_features,
    )
    from .models import Feedback, ModelRegistry, PredictionRecord
else:
    from config import (
        MIN_EPISODIC_TRAINING_SAMPLES,
        MIN_FEEDBACK_TRAINING_SAMPLES,
        MODEL_ARTIFACTS_DIR,
    )
    from features import (
        FEATURE_NAMES,
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
        vectorize_features,
    )
    from models import Feedback, ModelRegistry, PredictionRecord

_model_cache_lock = Lock()
_cached_model_version: Optional[str] = None
_cached_model_bundle: Optional[Dict[str, Any]] = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def clear_loaded_model_cache() -> None:
    global _cached_model_version, _cached_model_bundle
    with _model_cache_lock:
        _cached_model_version = None
        _cached_model_bundle = None


def get_learning_readiness(
    db: Session, user_id: Optional[str] = None
) -> Dict[str, Any]:
    episodic = load_chronological_episodic_dataset(db)
    ep_pos = sum(1 for e in episodic if e["completed"] == 1)
    ep_neg = len(episodic) - ep_pos
    episodic_ready = (
        len(episodic) >= MIN_EPISODIC_TRAINING_SAMPLES
        and ep_pos >= 20
        and ep_neg >= 20
    )

    fb_query = db.query(Feedback)
    pred_query = db.query(PredictionRecord).filter(
        PredictionRecord.outcome_verified == True,
        PredictionRecord.actual_label.isnot(None),
    )
    if user_id:
        fb_query = fb_query.filter(Feedback.user_id == user_id)
        pred_query = pred_query.filter(PredictionRecord.user_id == user_id)

    fb_rows = fb_query.all()
    verified_preds = pred_query.all()

    fb_pos = sum(1 for r in fb_rows if r.correct)
    fb_neg = len(fb_rows) - fb_pos
    pred_pos = sum(1 for r in verified_preds if r.actual_label == 1)
    pred_neg = sum(1 for r in verified_preds if r.actual_label == 0)

    # Verified prediction records with stored pre-prediction features are usable for feedback training
    usable_feedback_samples = sum(1 for r in verified_preds if r.features_snapshot)
    usable_pos = sum(1 for r in verified_preds if r.features_snapshot and r.actual_label == 1)
    usable_neg = sum(1 for r in verified_preds if r.features_snapshot and r.actual_label == 0)
    feedback_ready = (
        usable_feedback_samples >= MIN_FEEDBACK_TRAINING_SAMPLES
        and usable_pos >= 5
        and usable_neg >= 5
    )

    active_episodic = (
        db.query(ModelRegistry)
        .filter(
            ModelRegistry.is_personalized == False,
            ModelRegistry.is_active == True,
        )
        .order_by(ModelRegistry.promoted_at.desc(), ModelRegistry.created_at.desc())
        .first()
    )
    active_feedback = (
        db.query(ModelRegistry)
        .filter(
            ModelRegistry.model_type == "logistic_regression_feedback",
            ModelRegistry.is_active == True,
        )
        .order_by(ModelRegistry.created_at.desc())
        .first()
    )

    new_verified_since_fb_train = usable_feedback_samples - (
        (active_feedback.training_samples + active_feedback.validation_samples)
        if active_feedback
        else 0
    )

    return {
        "episodic_baseline": {
            "total_samples": len(episodic),
            "positive_completed": ep_pos,
            "negative_incomplete": ep_neg,
            "min_required": MIN_EPISODIC_TRAINING_SAMPLES,
            "ready_for_training": episodic_ready,
            "is_synthetic_only": True,
            "active_model": (
                {
                    "version": active_episodic.version,
                    "model_type": active_episodic.model_type,
                    "data_source": active_episodic.data_source,
                    "dataset_version": active_episodic.dataset_version,
                    "is_personalized": bool(active_episodic.is_personalized),
                    "limitations": active_episodic.limitations or [],
                    "metrics": active_episodic.metrics,
                    "promoted_at": (
                        active_episodic.promoted_at.isoformat()
                        if active_episodic.promoted_at
                        else None
                    ),
                }
                if active_episodic
                else None
            ),
        },
        "user_feedback_learning": {
            "total_feedback_records": len(fb_rows),
            "feedback_positive": fb_pos,
            "feedback_negative": fb_neg,
            "verified_outcome_records": len(verified_preds),
            "verified_positive": pred_pos,
            "verified_negative": pred_neg,
            "usable_training_samples": usable_feedback_samples,
            "min_required": MIN_FEEDBACK_TRAINING_SAMPLES,
            "threshold_note": (
                f"{MIN_FEEDBACK_TRAINING_SAMPLES} verified outcomes is an initial readiness threshold "
                "for baseline feedback training, not full statistical sufficiency for reliable personalization."
            ),
            "ready_for_training": feedback_ready,
            "retraining_recommended": bool(
                feedback_ready and new_verified_since_fb_train >= 10
            ),
            "status": (
                "ready"
                if feedback_ready
                else "disabled_insufficient_data"
            ),
            "is_personalized_active": bool(active_feedback is not None),
            "active_model": (
                {
                    "version": active_feedback.version,
                    "model_type": active_feedback.model_type,
                    "is_personalized": bool(active_feedback.is_personalized),
                    "metrics": active_feedback.metrics,
                }
                if active_feedback
                else None
            ),
        },
    }


def _evaluate_binary_model(
    model: Any,
    X_val: np.ndarray,
    y_val: np.ndarray,
    X_train: np.ndarray,
    y_train: np.ndarray,
) -> Dict[str, Any]:
    y_pred = model.predict(X_val)
    y_prob = model.predict_proba(X_val)[:, 1]

    dummy = DummyClassifier(strategy="most_frequent", random_state=42)
    dummy.fit(X_train, y_train)
    base_pred = dummy.predict(X_val)

    cm = confusion_matrix(y_val, y_pred, labels=[0, 1]).tolist()
    try:
        auc = round(float(roc_auc_score(y_val, y_prob)), 4)
    except Exception:
        auc = None

    return {
        "accuracy": round(float(accuracy_score(y_val, y_pred)), 4),
        "precision": round(float(precision_score(y_val, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_val, y_pred, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_val, y_pred, zero_division=0)), 4),
        "roc_auc": auc,
        "confusion_matrix": cm,
        "confusion_labels": ["incomplete_0", "completed_1"],
        "baseline_accuracy": round(float(accuracy_score(y_val, base_pred)), 4),
        "baseline_f1": round(float(f1_score(y_val, base_pred, zero_division=0)), 4),
    }


def _extract_feature_weights(fitted_model: Any) -> List[Dict[str, Any]]:
    clf = None
    if isinstance(fitted_model, Pipeline):
        clf = fitted_model.named_steps.get("clf")
    elif isinstance(fitted_model, CalibratedClassifierCV):
        cal = fitted_model.calibrated_classifiers_[0]
        est = getattr(cal, "estimator", None) or getattr(cal, "base_estimator", None)
        if isinstance(est, Pipeline):
            clf = est.named_steps.get("clf")

    if clf is None or not hasattr(clf, "coef_"):
        return []

    coefs = clf.coef_[0]
    pairs = [
        {"feature": name, "coefficient": round(float(w), 4)}
        for name, w in zip(FEATURE_NAMES, coefs)
    ]
    pairs.sort(key=lambda x: abs(x["coefficient"]), reverse=True)
    return pairs[:10]


def _register_and_maybe_promote(
    db: Session,
    model_type: str,
    data_source: str,
    model_obj: Any,
    metrics: Dict[str, Any],
    train_count: int,
    val_count: int,
    force_promote: bool = False,
    dataset_version: Optional[str] = None,
    feature_config: Optional[Dict[str, Any]] = None,
    limitations: Optional[List[str]] = None,
    is_personalized: bool = False,
) -> Dict[str, Any]:
    os.makedirs(MODEL_ARTIFACTS_DIR, exist_ok=True)
    ts_tag = _utcnow().strftime("%Y%m%d%H%M%S%f")
    version = f"{model_type}-v-{ts_tag}"
    artifact_path = os.path.join(MODEL_ARTIFACTS_DIR, f"{version}.pkl")

    # Never allow synthetic-only episodic models to be tagged as personalized models
    if data_source in {"synthetic_episodic", "chronological_episodic_memories"}:
        is_personalized = False

    bundle = {
        "version": version,
        "model_type": model_type,
        "data_source": data_source,
        "dataset_version": dataset_version,
        "feature_names": FEATURE_NAMES,
        "feature_config": feature_config or {"feature_names": FEATURE_NAMES, "feature_count": len(FEATURE_NAMES)},
        "limitations": limitations or [],
        "is_personalized": bool(is_personalized),
        "model": model_obj,
        "metrics": metrics,
    }
    with open(artifact_path, "wb") as f:
        pickle.dump(bundle, f)

    if is_personalized:
        current_actives = (
            db.query(ModelRegistry)
            .filter(
                ModelRegistry.model_type == model_type,
                ModelRegistry.is_active == True,
            )
            .all()
        )
    else:
        current_actives = (
            db.query(ModelRegistry)
            .filter(
                ModelRegistry.is_personalized == False,
                ModelRegistry.is_active == True,
            )
            .all()
        )
    current_active = current_actives[0] if current_actives else None

    promote = False
    reason = ""
    if force_promote or current_active is None:
        promote = True
        reason = "Promoted as active validated model."
    else:
        cur_f1 = float((current_active.metrics or {}).get("f1_score", 0.0))
        cur_acc = float((current_active.metrics or {}).get("accuracy", 0.0))
        new_f1 = float(metrics.get("f1_score", 0.0))
        new_acc = float(metrics.get("accuracy", 0.0))
        if new_f1 > cur_f1 or (new_f1 == cur_f1 and new_acc >= cur_acc):
            promote = True
            reason = f"Candidate outperformed or matched active model (F1 {new_f1} >= {cur_f1})."
        else:
            promote = False
            reason = f"Candidate rejected from activation: F1 {new_f1} < active {cur_f1}."

    if promote and current_actives:
        for active_row in current_actives:
            active_row.is_active = False

    record = ModelRegistry(
        version=version,
        model_type=model_type,
        data_source=data_source,
        dataset_version=dataset_version,
        feature_config=bundle["feature_config"],
        limitations=bundle["limitations"],
        is_personalized=bool(is_personalized),
        training_samples=train_count,
        validation_samples=val_count,
        metrics=metrics,
        artifact_path=artifact_path,
        is_active=promote,
        promoted_at=_utcnow() if promote else None,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    clear_loaded_model_cache()

    return {
        "status": "trained",
        "version": record.version,
        "model_type": record.model_type,
        "data_source": record.data_source,
        "dataset_version": record.dataset_version,
        "is_personalized": bool(record.is_personalized),
        "limitations": record.limitations or [],
        "promoted": promote,
        "promotion_reason": reason,
        "training_samples": train_count,
        "validation_samples": val_count,
        "metrics": metrics,
    }


def train_episodic_baseline(
    db: Session,
    force_promote: bool = False,
    calibrate: bool = True,
) -> Dict[str, Any]:
    """
    Train an interpretable Logistic Regression model on chronological historical
    episodic memories using strictly pre-prediction features (zero leakage).
    """
    dataset = load_chronological_episodic_dataset(db)
    pos_count = sum(1 for e in dataset if e["completed"] == 1)
    neg_count = len(dataset) - pos_count

    if len(dataset) < MIN_EPISODIC_TRAINING_SAMPLES or pos_count < 20 or neg_count < 20:
        return {
            "status": "disabled_insufficient_data",
            "trained": False,
            "samples_available": len(dataset),
            "samples_required": MIN_EPISODIC_TRAINING_SAMPLES,
            "reason": "Insufficient balanced episodic records for reproducible training.",
        }

    X_rows: List[List[float]] = []
    y_rows: List[int] = []

    for idx, ev in enumerate(dataset):
        prior_events = dataset[:idx]  # strictly earlier timestamps only
        feat_dict = extract_pre_prediction_features(
            scenario=ev["content"],
            target_dt=ev["timestamp"],
            category=ev["category"],
            duration_min=ev["duration_min"],
            prior_events=prior_events,
        )
        X_rows.append(vectorize_features(feat_dict))
        y_rows.append(int(ev["completed"]))

    X = np.array(X_rows, dtype=float)
    y = np.array(y_rows, dtype=int)

    # Strict chronological split: first 75% train, final 25% holdout validation
    split_idx = int(len(dataset) * 0.75)
    X_train, X_val = X[:split_idx], X[split_idx:]
    y_train, y_val = y[:split_idx], y[split_idx:]

    if len(set(y_train)) < 2 or len(set(y_val)) < 2:
        return {
            "status": "disabled_single_class_split",
            "trained": False,
            "reason": "Chronological split does not contain both positive and negative classes.",
        }

    base_pipeline = Pipeline(
        [
            ("scaler", StandardScaler()),
            (
                "clf",
                LogisticRegression(
                    max_iter=1000,
                    class_weight="balanced",
                    random_state=42,
                ),
            ),
        ]
    )

    can_calibrate = bool(
        calibrate
        and len(y_val) >= 50
        and sum(y_train == 1) >= 15
        and sum(y_train == 0) >= 15
    )

    if can_calibrate:
        model_obj: Any = CalibratedClassifierCV(
            base_pipeline, cv=3, method="sigmoid"
        )
        model_obj.fit(X_train, y_train)
    else:
        model_obj = base_pipeline
        model_obj.fit(X_train, y_train)

    metrics = _evaluate_binary_model(model_obj, X_val, y_val, X_train, y_train)
    metrics["calibrated"] = can_calibrate
    metrics["class_balance_train"] = {
        "incomplete_0": int(sum(y_train == 0)),
        "completed_1": int(sum(y_train == 1)),
    }
    metrics["class_balance_val"] = {
        "incomplete_0": int(sum(y_val == 0)),
        "completed_1": int(sum(y_val == 1)),
    }
    metrics["top_feature_weights"] = _extract_feature_weights(model_obj)
    metrics["split_strategy"] = "chronological_75_25"

    return _register_and_maybe_promote(
        db=db,
        model_type="logistic_regression_episodic",
        data_source="synthetic_episodic",
        model_obj=model_obj,
        metrics=metrics,
        train_count=int(len(y_train)),
        val_count=int(len(y_val)),
        force_promote=force_promote,
        dataset_version=f"episodic-legacy-{len(dataset)}",
        feature_config={"feature_names": FEATURE_NAMES, "feature_count": len(FEATURE_NAMES), "split": "chronological_75_25"},
        limitations=[
            "Trained strictly on synthetic episodic records, not verified real-user outcomes.",
            "56.7% of records belong to uniform incomplete_0 categories (Routine/Travel/Break).",
            "Not a personalized model.",
        ],
        is_personalized=False,
    )


def train_feedback_model(
    db: Session,
    user_id: Optional[str] = None,
    force_promote: bool = False,
) -> Dict[str, Any]:
    """
    Controlled training on verified user prediction outcomes.
    Remains disabled until enough real verified positive and negative outcomes exist.
    """
    query = db.query(PredictionRecord).filter(
        PredictionRecord.outcome_verified == True,
        PredictionRecord.actual_label.isnot(None),
        PredictionRecord.features_snapshot.isnot(None),
    )
    if user_id:
        query = query.filter(PredictionRecord.user_id == user_id)

    rows = query.order_by(PredictionRecord.created_at.asc()).all()
    pos_count = sum(1 for r in rows if r.actual_label == 1)
    neg_count = sum(1 for r in rows if r.actual_label == 0)

    if len(rows) < MIN_FEEDBACK_TRAINING_SAMPLES or pos_count < 5 or neg_count < 5:
        return {
            "status": "disabled_insufficient_data",
            "trained": False,
            "samples_available": len(rows),
            "positive_samples": pos_count,
            "negative_samples": neg_count,
            "samples_required": MIN_FEEDBACK_TRAINING_SAMPLES,
            "reason": "Insufficient reliable labelled user outcome data; feedback model training stays disabled.",
        }

    X = np.array([vectorize_features(r.features_snapshot) for r in rows], dtype=float)
    y = np.array([int(r.actual_label) for r in rows], dtype=int)

    split_idx = max(1, int(len(rows) * 0.75))
    X_train, X_val = X[:split_idx], X[split_idx:]
    y_train, y_val = y[:split_idx], y[split_idx:]

    if len(set(y_train)) < 2 or len(set(y_val)) < 2:
        return {
            "status": "disabled_single_class_split",
            "trained": False,
            "samples_available": len(rows),
            "reason": "Validation or training split lacks both positive and negative outcomes.",
        }

    pipeline = Pipeline(
        [
            ("scaler", StandardScaler()),
            (
                "clf",
                LogisticRegression(
                    max_iter=1000,
                    class_weight="balanced",
                    random_state=42,
                ),
            ),
        ]
    )
    pipeline.fit(X_train, y_train)
    metrics = _evaluate_binary_model(pipeline, X_val, y_val, X_train, y_train)
    metrics["calibrated"] = False
    metrics["top_feature_weights"] = _extract_feature_weights(pipeline)
    metrics["split_strategy"] = "chronological_75_25"

    return _register_and_maybe_promote(
        db=db,
        model_type="logistic_regression_feedback",
        data_source="verified_user_outcomes",
        model_obj=pipeline,
        metrics=metrics,
        train_count=int(len(y_train)),
        val_count=int(len(y_val)),
        force_promote=force_promote,
        dataset_version=f"verified-feedback-{len(rows)}",
        feature_config={"feature_names": FEATURE_NAMES, "feature_count": len(FEATURE_NAMES), "split": "chronological_75_25"},
        limitations=[
            "Personalized baseline trained on verified user prediction outcomes; reliability scales with outcome volume."
        ],
        is_personalized=True,
    )


def rollback_active_model(version: str, db: Session) -> Dict[str, Any]:
    target = db.query(ModelRegistry).filter(ModelRegistry.version == version).first()
    if target is None:
        raise ValueError(f"Model version '{version}' not found.")
    if not os.path.exists(target.artifact_path):
        raise FileNotFoundError(
            f"Artifact file missing for model '{version}': {target.artifact_path}"
        )

    if target.is_personalized:
        others = (
            db.query(ModelRegistry)
            .filter(
                ModelRegistry.model_type == target.model_type,
                ModelRegistry.is_active == True,
            )
            .all()
        )
    else:
        others = (
            db.query(ModelRegistry)
            .filter(
                ModelRegistry.is_personalized == False,
                ModelRegistry.is_active == True,
            )
            .all()
        )
    for row in others:
        row.is_active = False

    target.is_active = True
    target.promoted_at = _utcnow()
    db.commit()
    clear_loaded_model_cache()

    return {
        "status": "rolled_back",
        "active_version": target.version,
        "model_type": target.model_type,
        "data_source": target.data_source,
        "dataset_version": target.dataset_version,
        "is_personalized": bool(target.is_personalized),
        "limitations": target.limitations or [],
        "metrics": target.metrics,
    }


def _is_safe_artifact_path(artifact_path: Optional[str]) -> bool:
    if not artifact_path:
        return False
    base_dir = os.path.realpath(MODEL_ARTIFACTS_DIR)
    resolved = os.path.realpath(artifact_path)
    try:
        return os.path.commonpath([base_dir, resolved]) == base_dir and os.path.isfile(resolved)
    except ValueError:
        return False


def _load_active_model_bundle(db: Session) -> Optional[Dict[str, Any]]:
    global _cached_model_version, _cached_model_bundle

    # Prefer validated user feedback model when available; else validated episodic baseline
    active = (
        db.query(ModelRegistry)
        .filter(
            ModelRegistry.model_type == "logistic_regression_feedback",
            ModelRegistry.is_active == True,
        )
        .order_by(ModelRegistry.promoted_at.desc(), ModelRegistry.created_at.desc())
        .first()
    )
    if active is None:
        active = (
            db.query(ModelRegistry)
            .filter(
                ModelRegistry.is_personalized == False,
                ModelRegistry.is_active == True,
            )
            .order_by(ModelRegistry.promoted_at.desc(), ModelRegistry.created_at.desc())
            .first()
        )
    if active is None or not _is_safe_artifact_path(active.artifact_path):
        return None

    with _model_cache_lock:
        if _cached_model_version == active.version and _cached_model_bundle is not None:
            return _cached_model_bundle
        try:
            with open(active.artifact_path, "rb") as f:
                bundle = pickle.load(f)
            bundle.setdefault("data_source", active.data_source)
            bundle.setdefault("dataset_version", active.dataset_version)
            bundle.setdefault("is_personalized", bool(active.is_personalized))
            bundle.setdefault("limitations", active.limitations or [])
            _cached_model_version = active.version
            _cached_model_bundle = bundle
            return bundle
        except Exception:
            return None


def predict_with_active_model(
    feature_dict: Dict[str, float],
    db: Session,
) -> Optional[Dict[str, Any]]:
    bundle = _load_active_model_bundle(db)
    if bundle is None:
        return None
    model = bundle.get("model")
    if model is None:
        return None

    X = np.array([vectorize_features(feature_dict)], dtype=float)
    prob_pos = float(model.predict_proba(X)[0][1])
    pred_label = int(prob_pos >= 0.5)
    metrics = bundle.get("metrics") or {}

    return {
        "model_version": bundle.get("version"),
        "model_type": bundle.get("model_type"),
        "data_source": bundle.get("data_source"),
        "dataset_version": bundle.get("dataset_version"),
        "is_personalized": bool(bundle.get("is_personalized", False)),
        "limitations": bundle.get("limitations") or [],
        "probability_positive": round(prob_pos, 4),
        "probability_pct": round(prob_pos * 100.0, 1),
        "predicted_label": pred_label,
        "calibrated": bool(metrics.get("calibrated", False) or metrics.get("calibration_applied", False)),
        "validation_f1": metrics.get("f1_score"),
        "brier_score": metrics.get("brier_score"),
    }
