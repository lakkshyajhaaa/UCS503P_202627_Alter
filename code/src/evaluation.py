from datetime import datetime, timezone
import hashlib
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import (
    GradientBoostingClassifier,
    HistGradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import ParameterGrid, TimeSeriesSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.utils.class_weight import compute_sample_weight
from sqlalchemy.orm import Session

if __package__:
    from .features import (
        FEATURE_NAMES,
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
        vectorize_features,
    )
    from .models import EvaluationRun, Feedback, Memory, MemoryEmbedding, MemoryType, PredictionRecord
else:
    from features import (
        FEATURE_NAMES,
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
        vectorize_features,
    )
    from models import EvaluationRun, Feedback, Memory, MemoryEmbedding, MemoryType, PredictionRecord


RANDOM_STATE = 42

ABLATION_DROP_GROUPS: Dict[str, List[str]] = {
    "all_features": [],
    "without_category_features": [
        "is_fixed_commitment",
        "category_completion_rate",
        "cat_academic",
        "cat_personal_skill",
        "cat_leisure_content",
        "cat_routine_travel_break",
    ],
    "without_historical_behavior": [
        "historical_completion_rate",
        "category_completion_rate",
        "recent_7d_completion_rate",
        "prior_streak",
        "behavioral_consistency",
    ],
    "without_semantic_features": [
        "semantic_similarity_top",
        "user_preference_weight",
        "relevant_feedback_alignment",
    ],
    "without_calendar_features": [
        "calendar_conflict_count",
        "hour_of_day",
        "hour_sin",
        "hour_cos",
        "day_of_week_num",
        "is_weekend",
        "duration_min",
    ],
}

SYNTHETIC_MODEL_LIMITATIONS: List[str] = [
    "Trained strictly on 663 synthetic episodic records, not verified real-user outcomes.",
    "56.7% of records belong to Routine/Travel/Break categories with 100% incomplete_0 labels.",
    "Personalized feedback training remains disabled until sufficient verified real-user outcomes exist.",
    "Only applicable to scenarios matching the episodic activity-completion objective.",
]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _cosine_np(vec_a: Optional[np.ndarray], vec_b: Optional[np.ndarray]) -> float:
    if vec_a is None or vec_b is None:
        return 0.0
    denom = float(np.linalg.norm(vec_a) * np.linalg.norm(vec_b))
    if denom <= 1e-12:
        return 0.0
    score = float(np.dot(vec_a, vec_b) / denom)
    return max(0.0, min(1.0, score))


def compute_dataset_version(dataset: List[Dict[str, Any]]) -> str:
    if not dataset:
        return "episodic-empty"
    pos = sum(1 for row in dataset if row["completed"] == 1)
    neg = len(dataset) - pos
    sig = "|".join(
        [
            str(len(dataset)),
            str(pos),
            str(neg),
            dataset[0]["timestamp"].isoformat(),
            dataset[-1]["timestamp"].isoformat(),
        ]
    )
    digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:8]
    return f"episodic-v1-{len(dataset)}-{digest}"


def build_chronological_feature_dataset(
    db: Session,
) -> Dict[str, Any]:
    """
    Build a strictly chronological, zero-leakage feature matrix from episodic memories.
    Only prior events (timestamp < current_event.timestamp) contribute historical and
    semantic-similarity features.
    """
    dataset = load_chronological_episodic_dataset(db)
    emb_rows = (
        db.query(MemoryEmbedding.memory_id, MemoryEmbedding.embedding)
        .filter(MemoryEmbedding.model_name == "sentence-transformers/all-MiniLM-L6-v2")
        .all()
    )
    if not emb_rows:
        emb_rows = db.query(MemoryEmbedding.memory_id, MemoryEmbedding.embedding).all()
    emb_map: Dict[str, np.ndarray] = {}
    for mem_id, raw_vec in emb_rows:
        if raw_vec and mem_id not in emb_map:
            arr = np.asarray(raw_vec, dtype=np.float32)
            norm = float(np.linalg.norm(arr))
            if norm > 1e-12:
                emb_map[mem_id] = arr / norm

    X_rows: List[List[float]] = []
    y_rows: List[int] = []

    for idx, ev in enumerate(dataset):
        # Strictly earlier timestamps only to avoid same-minute tie leakage
        prior_events = [p for p in dataset[:idx] if p["timestamp"] < ev["timestamp"]]

        top_sem = 0.0
        cur_vec = emb_map.get(ev["memory_id"])
        if cur_vec is not None and prior_events:
            p_vecs = [emb_map[p["memory_id"]] for p in prior_events[-120:] if p["memory_id"] in emb_map]
            if p_vecs:
                sims = np.dot(np.vstack(p_vecs), cur_vec)
                top_sem = round(max(0.0, min(1.0, float(np.max(sims)))), 4)

        feat_dict = extract_pre_prediction_features(
            scenario=ev["content"],
            target_dt=ev["timestamp"],
            category=ev["category"],
            duration_min=ev["duration_min"],
            prior_events=prior_events,
            semantic_similarity_top=top_sem,
        )
        X_rows.append(vectorize_features(feat_dict))
        y_rows.append(int(ev["completed"]))

    X = np.array(X_rows, dtype=float) if X_rows else np.empty((0, len(FEATURE_NAMES)), dtype=float)
    y = np.array(y_rows, dtype=int) if y_rows else np.empty((0,), dtype=int)

    n = len(dataset)
    train_end = int(0.60 * n)
    val_end = int(0.80 * n)

    return {
        "dataset": dataset,
        "dataset_version": compute_dataset_version(dataset),
        "X": X,
        "y": y,
        "train_end": train_end,
        "val_end": val_end,
        "X_train": X[:train_end],
        "y_train": y[:train_end],
        "X_val": X[train_end:val_end],
        "y_val": y[train_end:val_end],
        "X_test": X[val_end:],
        "y_test": y[val_end:],
    }


def _safe_pearson(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 2:
        return 0.0
    x_std = float(np.std(x))
    y_std = float(np.std(y))
    if x_std <= 1e-12 or y_std <= 1e-12:
        return 0.0
    val = float(np.corrcoef(x, y)[0, 1])
    return 0.0 if not math.isfinite(val) else round(val, 4)


def run_dataset_quality_audit(
    db: Session,
    preloaded_bundle: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Audit the synthetic episodic dataset and real verified feedback outcomes
    without synthesizing any missing values or target labels.
    """
    bundle = preloaded_bundle or build_chronological_feature_dataset(db)
    dataset = bundle["dataset"]
    X = bundle["X"]
    y = bundle["y"]

    total_memories = db.query(Memory).count()
    verified_outcomes = (
        db.query(PredictionRecord)
        .filter(
            PredictionRecord.outcome_verified == True,
            PredictionRecord.actual_label.isnot(None),
        )
        .count()
    )
    feedback_count = db.query(Feedback).count()

    def _is_missing_meta(val: Any) -> bool:
        if val is None:
            return True
        if isinstance(val, float) and not math.isfinite(val):
            return True
        if isinstance(val, str) and val.strip().lower() in {"", "nan", "none", "null"}:
            return True
        return False

    episodic_rows = (
        db.query(Memory)
        .filter(Memory.memory_type == MemoryType.EPISODIC)
        .all()
    )
    missing_energy = sum(
        1 for m in episodic_rows if _is_missing_meta((m.metadata_ or {}).get("energy_level"))
    )
    missing_distraction = sum(
        1 for m in episodic_rows if _is_missing_meta((m.metadata_ or {}).get("distraction_level"))
    )
    missing_duration_meta = sum(
        1 for m in episodic_rows if _is_missing_meta((m.metadata_ or {}).get("duration"))
    )

    seen_contents = set()
    dup_contents = 0
    seen_time_cat = set()
    dup_time_cat = 0
    for ev in dataset:
        c = ev["content"].strip()
        if c in seen_contents:
            dup_contents += 1
        seen_contents.add(c)

        tc = (ev["timestamp"].isoformat(), ev["category"])
        if tc in seen_time_cat:
            dup_time_cat += 1
        seen_time_cat.add(tc)

    category_breakdown: Dict[str, Dict[str, Any]] = {}
    for ev in dataset:
        cat = ev["category"]
        if cat not in category_breakdown:
            category_breakdown[cat] = {"incomplete_0": 0, "completed_1": 0, "total": 0}
        category_breakdown[cat]["total"] += 1
        if ev["completed"] == 1:
            category_breakdown[cat]["completed_1"] += 1
        else:
            category_breakdown[cat]["incomplete_0"] += 1

    uniform_categories: List[str] = []
    uniform_rows = 0
    flexible_categories: List[str] = []
    flexible_pos = 0
    flexible_total = 0

    for cat, counts in category_breakdown.items():
        counts["completion_rate"] = round(counts["completed_1"] / max(1, counts["total"]), 4)
        if counts["completed_1"] == 0 or counts["incomplete_0"] == 0:
            counts["is_uniform_label"] = True
            uniform_categories.append(cat)
            uniform_rows += counts["total"]
        else:
            counts["is_uniform_label"] = False
            flexible_categories.append(cat)
            flexible_total += counts["total"]
            flexible_pos += counts["completed_1"]

    pos_count = int(np.sum(y == 1)) if len(y) else 0
    neg_count = int(np.sum(y == 0)) if len(y) else 0
    total_ep = len(dataset)

    correlations: List[Dict[str, Any]] = []
    if len(y) > 1:
        for idx, name in enumerate(FEATURE_NAMES):
            correlations.append(
                {
                    "feature": name,
                    "pearson_r": _safe_pearson(X[:, idx], y),
                }
            )
        correlations.sort(key=lambda item: abs(item["pearson_r"]), reverse=True)

    return {
        "dataset_version": bundle["dataset_version"],
        "total_memories": total_memories,
        "episodic_records": total_ep,
        "verified_user_outcomes": verified_outcomes,
        "feedback_records": feedback_count,
        "date_range": (
            {
                "start": dataset[0]["timestamp"].isoformat(),
                "end": dataset[-1]["timestamp"].isoformat(),
            }
            if dataset
            else None
        ),
        "class_distribution": {
            "incomplete_0": neg_count,
            "completed_1": pos_count,
            "positive_rate": round(pos_count / max(1, total_ep), 4),
            "imbalance_ratio_neg_to_pos": round(neg_count / max(1, pos_count), 2),
        },
        "missing_values": {
            "energy_level_missing": missing_energy,
            "distraction_level_missing": missing_distraction,
            "duration_metadata_missing": missing_duration_meta,
            "note": "energy_level and distraction_level are excluded from features to avoid sparsity/post-hoc leakage.",
        },
        "duplicate_records": {
            "duplicate_exact_contents": dup_contents,
            "duplicate_timestamp_category_pairs": dup_time_cat,
        },
        "uniform_label_categories": uniform_categories,
        "uniform_category_share": round(uniform_rows / max(1, total_ep), 4),
        "uniform_category_rows": uniform_rows,
        "flexible_subset": {
            "categories": flexible_categories,
            "rows": flexible_total,
            "completed_1": flexible_pos,
            "incomplete_0": flexible_total - flexible_pos,
            "completion_rate": round(flexible_pos / max(1, flexible_total), 4),
        },
        "category_breakdown": category_breakdown,
        "feature_correlations": correlations,
        "leakage_checks": {
            "chronological_ordering_enforced": True,
            "strict_prior_timestamp_filter": True,
            "post_hoc_metadata_excluded": ["energy_level", "distraction_level"],
            "training_only_scaling": True,
        },
        "accuracy_inflation_diagnosis": (
            f"The earlier 89.16% Logistic Regression validation accuracy is largely driven by synthetic schedule structure: "
            f"{uniform_rows}/{total_ep} rows ({round(100 * uniform_rows / max(1, total_ep), 1)}%) belong to "
            f"{', '.join(uniform_categories) or 'none'} which have 100% incomplete_0 labels. Category indicators "
            f"and prior category_completion_rate allow near-deterministic separation of those fixed commitments, while "
            f"genuine behavioral uncertainty resides inside the {flexible_total} flexible-category rows."
        ),
    }


def _compute_metrics_dict(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    y_prob: np.ndarray,
    inference_time_ms: float = 0.0,
    train_time_ms: float = 0.0,
) -> Dict[str, Any]:
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1]).tolist()
    try:
        roc_auc = round(float(roc_auc_score(y_true, y_prob)), 4)
    except Exception:
        roc_auc = None
    try:
        pr_auc = round(float(average_precision_score(y_true, y_prob)), 4)
    except Exception:
        pr_auc = None
    try:
        brier = round(float(brier_score_loss(y_true, y_prob)), 4)
    except Exception:
        brier = None

    return {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y_true, y_pred)), 4),
        "precision": round(float(precision_score(y_true, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, y_pred, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_true, y_pred, zero_division=0)), 4),
        "roc_auc": roc_auc,
        "pr_auc": pr_auc,
        "brier_score": brier,
        "confusion_matrix": cm,
        "confusion_labels": ["incomplete_0", "completed_1"],
        "train_time_ms": round(float(train_time_ms), 2),
        "inference_time_ms": round(float(inference_time_ms), 2),
    }


def _fit_and_eval_candidate(
    model_name: str,
    base_estimator: Any,
    param_grid: Dict[str, List[Any]],
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    X_test: np.ndarray,
    y_test: np.ndarray,
    supports_sample_weight_flag: bool = False,
) -> Tuple[Any, Dict[str, Any]]:
    """
    Perform chronological TimeSeriesSplit hyperparameter tuning strictly on (X_train, y_train),
    check sigmoid calibration against validation Brier score, and evaluate on validation & untouched test.
    """
    t0 = time.perf_counter()
    best_params: Dict[str, Any] = {}
    best_cv_score = -1.0

    if param_grid and len(np.unique(y_train)) >= 2 and len(y_train) >= 40:
        tscv = TimeSeriesSplit(n_splits=3)
        grid = list(ParameterGrid(param_grid))
        for params in grid:
            use_balanced_sw = False
            clean_params = dict(params)
            if "__sample_weight_mode" in clean_params:
                use_balanced_sw = clean_params.pop("__sample_weight_mode") == "balanced"

            fold_scores: List[float] = []
            valid_grid = True
            for tr_idx, va_idx in tscv.split(X_train):
                X_tr_f, y_tr_f = X_train[tr_idx], y_train[tr_idx]
                X_va_f, y_va_f = X_train[va_idx], y_train[va_idx]
                if len(np.unique(y_tr_f)) < 2 or len(np.unique(y_va_f)) < 2:
                    continue
                est = clone(base_estimator)
                est.set_params(**clean_params)
                if supports_sample_weight_flag and use_balanced_sw:
                    sw = compute_sample_weight(class_weight="balanced", y=y_tr_f)
                    est.fit(X_tr_f, y_tr_f, sample_weight=sw)
                else:
                    est.fit(X_tr_f, y_tr_f)
                preds_f = est.predict(X_va_f)
                fold_scores.append(float(balanced_accuracy_score(y_va_f, preds_f)))
            if fold_scores and valid_grid:
                mean_score = float(np.mean(fold_scores))
                if mean_score > best_cv_score:
                    best_cv_score = mean_score
                    best_params = dict(params)

    use_balanced_sw_final = False
    clean_final_params = dict(best_params)
    if "__sample_weight_mode" in clean_final_params:
        use_balanced_sw_final = clean_final_params.pop("__sample_weight_mode") == "balanced"

    raw_model = clone(base_estimator)
    if clean_final_params:
        raw_model.set_params(**clean_final_params)
    if supports_sample_weight_flag and use_balanced_sw_final:
        sw_train = compute_sample_weight(class_weight="balanced", y=y_train)
        raw_model.fit(X_train, y_train, sample_weight=sw_train)
    else:
        raw_model.fit(X_train, y_train)

    # Check whether sigmoid probability calibration (fit on train only) improves val Brier score
    final_model = raw_model
    calibration_applied = False
    raw_val_prob = raw_model.predict_proba(X_val)[:, 1]
    raw_val_brier = float(brier_score_loss(y_val, raw_val_prob))

    if model_name != "majority_baseline" and len(np.unique(y_train)) >= 2 and min(np.bincount(y_train)) >= 6:
        try:
            cal_model = CalibratedClassifierCV(clone(raw_model), method="sigmoid", cv=3)
            cal_model.fit(X_train, y_train)
            cal_val_prob = cal_model.predict_proba(X_val)[:, 1]
            cal_val_brier = float(brier_score_loss(y_val, cal_val_prob))
            # Prefer calibrated probabilities only if they improve Brier score without losing F1
            cal_val_pred = cal_model.predict(X_val)
            raw_val_pred = raw_model.predict(X_val)
            if cal_val_brier < raw_val_brier and f1_score(y_val, cal_val_pred, zero_division=0) >= f1_score(y_val, raw_val_pred, zero_division=0) - 0.02:
                final_model = cal_model
                calibration_applied = True
        except Exception:
            pass

    train_ms = (time.perf_counter() - t0) * 1000.0

    t_val = time.perf_counter()
    val_pred = final_model.predict(X_val)
    val_prob = final_model.predict_proba(X_val)[:, 1]
    val_inf_ms = (time.perf_counter() - t_val) * 1000.0

    t_test = time.perf_counter()
    test_pred = final_model.predict(X_test)
    test_prob = final_model.predict_proba(X_test)[:, 1]
    test_inf_ms = (time.perf_counter() - t_test) * 1000.0

    return final_model, {
        "model_name": model_name,
        "best_params": {k: v for k, v in best_params.items()},
        "cv_balanced_accuracy": round(best_cv_score, 4) if best_cv_score >= 0 else None,
        "calibration_applied": calibration_applied,
        "validation": _compute_metrics_dict(
            y_val, val_pred, val_prob, inference_time_ms=val_inf_ms, train_time_ms=train_ms
        ),
        "test": _compute_metrics_dict(
            y_test, test_pred, test_prob, inference_time_ms=test_inf_ms, train_time_ms=train_ms
        ),
    }


def _extract_lr_coefficients(lr_model: Any) -> List[Dict[str, Any]]:
    clf = None
    if isinstance(lr_model, Pipeline):
        clf = lr_model.named_steps.get("clf")
    elif isinstance(lr_model, CalibratedClassifierCV):
        cal = lr_model.calibrated_classifiers_[0]
        est = getattr(cal, "estimator", None) or getattr(cal, "base_estimator", None)
        if isinstance(est, Pipeline):
            clf = est.named_steps.get("clf")
    if clf is None or not hasattr(clf, "coef_"):
        return []
    coefs = clf.coef_[0]
    items = [
        {"feature": name, "standardized_coef": round(float(w), 4), "abs_coef": round(abs(float(w)), 4)}
        for name, w in zip(FEATURE_NAMES, coefs)
    ]
    items.sort(key=lambda r: r["abs_coef"], reverse=True)
    return items


def _run_ablation_suite(
    model_factory: Any,
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    X_test: np.ndarray,
    y_test: np.ndarray,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    name_to_idx = {name: i for i, name in enumerate(FEATURE_NAMES)}

    for group_name, drop_cols in ABLATION_DROP_GROUPS.items():
        keep_indices = [
            name_to_idx[name] for name in FEATURE_NAMES if name not in set(drop_cols)
        ]
        est = clone(model_factory)
        t0 = time.perf_counter()
        est.fit(X_train[:, keep_indices], y_train)
        tr_ms = (time.perf_counter() - t0) * 1000.0

        val_pred = est.predict(X_val[:, keep_indices])
        val_prob = est.predict_proba(X_val[:, keep_indices])[:, 1]
        test_pred = est.predict(X_test[:, keep_indices])
        test_prob = est.predict_proba(X_test[:, keep_indices])[:, 1]

        results.append(
            {
                "ablation_group": group_name,
                "dropped_features": drop_cols,
                "kept_feature_count": len(keep_indices),
                "validation": _compute_metrics_dict(y_val, val_pred, val_prob, train_time_ms=tr_ms),
                "test": _compute_metrics_dict(y_test, test_pred, test_prob, train_time_ms=tr_ms),
            }
        )
    return results


def run_phase5_evaluation(
    db: Session,
    promote_best: bool = False,
    force_promote: bool = False,
) -> Dict[str, Any]:
    """
    Run the complete Phase 5 evaluation pipeline:
      1. Dataset quality audit (synthetic vs real, uniform categories, leakage check).
      2. Chronological train (60%) / validation (20%) / final holdout test (20%) splits.
      3. Controlled 5-model comparison with train-only TimeSeriesSplit CV hyperparameter tuning.
      4. Validation-set selection + untouched final test reporting + Brier calibration check.
      5. Logistic Regression standardized coefficients, permutation feature importance, and ablations.
      6. Persist EvaluationRun snapshot and optionally register/promote the best synthetic episodic model.
    """
    bundle = build_chronological_feature_dataset(db)
    audit = run_dataset_quality_audit(db, preloaded_bundle=bundle)
    X_train, y_train = bundle["X_train"], bundle["y_train"]
    X_val, y_val = bundle["X_val"], bundle["y_val"]
    X_test, y_test = bundle["X_test"], bundle["y_test"]
    dataset = bundle["dataset"]
    train_end = bundle["train_end"]
    val_end = bundle["val_end"]

    if len(X_train) < 30 or len(X_val) < 10 or len(X_test) < 10:
        raise ValueError("Insufficient episodic samples for 60/20/20 chronological split evaluation.")

    split_summary = {
        "strategy": "chronological_60_20_20",
        "random_state": RANDOM_STATE,
        "train_count": int(len(X_train)),
        "validation_count": int(len(X_val)),
        "test_count": int(len(X_test)),
        "train_positive_rate": round(float(np.mean(y_train)), 4),
        "validation_positive_rate": round(float(np.mean(y_val)), 4),
        "test_positive_rate": round(float(np.mean(y_test)), 4),
        "train_range": {
            "start": dataset[0]["timestamp"].isoformat(),
            "end": dataset[train_end - 1]["timestamp"].isoformat(),
        },
        "validation_range": {
            "start": dataset[train_end]["timestamp"].isoformat(),
            "end": dataset[val_end - 1]["timestamp"].isoformat(),
        },
        "test_range": {
            "start": dataset[val_end]["timestamp"].isoformat(),
            "end": dataset[-1]["timestamp"].isoformat(),
        },
    }

    candidates = [
        (
            "majority_baseline",
            DummyClassifier(strategy="most_frequent", random_state=RANDOM_STATE),
            {},
            False,
        ),
        (
            "logistic_regression",
            Pipeline(
                [
                    ("scaler", StandardScaler()),
                    ("clf", LogisticRegression(max_iter=1000, random_state=RANDOM_STATE)),
                ]
            ),
            {"clf__C": [0.1, 1.0, 3.0], "clf__class_weight": [None, "balanced"]},
            False,
        ),
        (
            "random_forest",
            RandomForestClassifier(random_state=RANDOM_STATE, n_jobs=1),
            {
                "n_estimators": [60],
                "max_depth": [4, 8],
                "class_weight": ["balanced", None],
            },
            False,
        ),
        (
            "gradient_boosting",
            GradientBoostingClassifier(random_state=RANDOM_STATE),
            {
                "n_estimators": [60],
                "learning_rate": [0.05, 0.1],
                "max_depth": [2, 3],
                "__sample_weight_mode": ["none", "balanced"],
            },
            True,
        ),
        (
            "hist_gradient_boosting",
            HistGradientBoostingClassifier(random_state=RANDOM_STATE, early_stopping=False),
            {
                "max_iter": [60],
                "learning_rate": [0.05, 0.1],
                "max_depth": [3, 5],
                "class_weight": [None, "balanced"],
            },
            False,
        ),
    ]

    fitted_models: Dict[str, Any] = {}
    comparison_results: List[Dict[str, Any]] = []

    for name, est, grid, supports_sw in candidates:
        fitted, report = _fit_and_eval_candidate(
            name,
            est,
            grid,
            X_train,
            y_train,
            X_val,
            y_val,
            X_test,
            y_test,
            supports_sample_weight_flag=supports_sw,
        )
        fitted_models[name] = fitted
        comparison_results.append(report)

    # Select best model strictly from validation metrics (never peeking at test set)
    non_dummy = [r for r in comparison_results if r["model_name"] != "majority_baseline"]
    non_dummy.sort(
        key=lambda r: (
            r["validation"]["f1_score"],
            r["validation"]["balanced_accuracy"],
            r["validation"]["roc_auc"] or 0.0,
            -(r["validation"]["brier_score"] if r["validation"]["brier_score"] is not None else 1.0),
        ),
        reverse=True,
    )
    best_report = non_dummy[0]
    best_model_name = best_report["model_name"]
    best_estimator = fitted_models[best_model_name]

    # Flexible subset accuracy check (Non-uniform categories only) on validation & test
    fixed_idx = FEATURE_NAMES.index("is_fixed_commitment")
    flex_val_mask = X_val[:, fixed_idx] == 0.0
    flex_test_mask = X_test[:, fixed_idx] == 0.0
    flexible_eval = {}
    if int(np.sum(flex_val_mask)) > 0 and int(np.sum(flex_test_mask)) > 0:
        bv_pred = best_estimator.predict(X_val[flex_val_mask])
        bt_pred = best_estimator.predict(X_test[flex_test_mask])
        flexible_eval = {
            "best_model": best_model_name,
            "validation_flexible_count": int(np.sum(flex_val_mask)),
            "validation_flexible_accuracy": round(float(accuracy_score(y_val[flex_val_mask], bv_pred)), 4),
            "validation_flexible_f1": round(float(f1_score(y_val[flex_val_mask], bv_pred, zero_division=0)), 4),
            "test_flexible_count": int(np.sum(flex_test_mask)),
            "test_flexible_accuracy": round(float(accuracy_score(y_test[flex_test_mask], bt_pred)), 4),
            "test_flexible_f1": round(float(f1_score(y_test[flex_test_mask], bt_pred, zero_division=0)), 4),
        }

    # Permutation importance on validation set ONLY
    perm = permutation_importance(
        best_estimator,
        X_val,
        y_val,
        n_repeats=5,
        random_state=RANDOM_STATE,
        scoring="f1",
    )
    perm_items = [
        {
            "feature": name,
            "importance_mean": round(float(m), 4),
            "importance_std": round(float(s), 4),
        }
        for name, m, s in zip(FEATURE_NAMES, perm.importances_mean, perm.importances_std)
    ]
    perm_items.sort(key=lambda r: r["importance_mean"], reverse=True)

    lr_coefs = _extract_lr_coefficients(fitted_models["logistic_regression"])

    # Run feature ablation on Logistic Regression with best tuned params for fair linear drop comparison
    lr_best_params = next(
        r["best_params"] for r in comparison_results if r["model_name"] == "logistic_regression"
    )
    lr_ablation_base = Pipeline(
        [
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=1000, random_state=RANDOM_STATE)),
        ]
    )
    if lr_best_params:
        lr_ablation_base.set_params(**lr_best_params)
    ablation_results = _run_ablation_suite(
        lr_ablation_base,
        X_train,
        y_train,
        X_val,
        y_val,
        X_test,
        y_test,
    )

    eval_row = EvaluationRun(
        dataset_version=bundle["dataset_version"],
        dataset_audit=audit,
        split_summary=split_summary,
        comparison_results=comparison_results,
        ablation_results=ablation_results,
        permutation_importance=perm_items,
        best_model_name=best_model_name,
    )
    db.add(eval_row)
    db.commit()
    db.refresh(eval_row)

    promotion_result = None
    if promote_best:
        if __package__:
            from .ml_pipeline import _register_and_maybe_promote
        else:
            from ml_pipeline import _register_and_maybe_promote

        model_metrics = {
            **best_report["validation"],
            "test_metrics": best_report["test"],
            "best_params": best_report["best_params"],
            "calibration_applied": best_report["calibration_applied"],
            "flexible_subset_eval": flexible_eval,
        }
        promotion_result = _register_and_maybe_promote(
            db=db,
            model_type=f"episodic_completion_{best_model_name}",
            data_source="synthetic_episodic",
            model_obj=best_estimator,
            metrics=model_metrics,
            train_count=int(len(X_train)),
            val_count=int(len(X_val)),
            force_promote=force_promote,
            dataset_version=bundle["dataset_version"],
            feature_config={
                "feature_names": FEATURE_NAMES,
                "feature_count": len(FEATURE_NAMES),
                "split": split_summary,
                "ablation_base": "logistic_regression",
            },
            limitations=SYNTHETIC_MODEL_LIMITATIONS,
            is_personalized=False,
        )

    return {
        "evaluation_id": eval_row.id,
        "created_at": eval_row.created_at.isoformat() if eval_row.created_at else _utcnow().isoformat(),
        "dataset_version": bundle["dataset_version"],
        "dataset_audit": audit,
        "split_summary": split_summary,
        "comparison_results": comparison_results,
        "best_model_name": best_model_name,
        "best_model_selection_basis": "Highest validation F1, balanced_accuracy, ROC AUC, lowest Brier score (test set untouched during selection).",
        "flexible_subset_eval": flexible_eval,
        "logistic_regression_coefficients": lr_coefs,
        "permutation_importance": perm_items,
        "ablation_results": ablation_results,
        "ablation_model": "logistic_regression",
        "limitations": SYNTHETIC_MODEL_LIMITATIONS,
        "is_personalized": False,
        "promotion_result": promotion_result,
    }


def get_latest_evaluation_summary(db: Session) -> Optional[Dict[str, Any]]:
    row = (
        db.query(EvaluationRun)
        .order_by(EvaluationRun.created_at.desc())
        .first()
    )
    if row is None:
        return None
    best_report = next(
        (r for r in (row.comparison_results or []) if r.get("model_name") == row.best_model_name),
        None,
    )
    return {
        "evaluation_id": row.id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "dataset_version": row.dataset_version,
        "dataset_audit": row.dataset_audit,
        "split_summary": row.split_summary,
        "comparison_results": row.comparison_results,
        "ablation_results": row.ablation_results,
        "permutation_importance": row.permutation_importance,
        "best_model_name": row.best_model_name,
        "best_model_report": best_report,
        "limitations": SYNTHETIC_MODEL_LIMITATIONS,
        "is_personalized": False,
    }
