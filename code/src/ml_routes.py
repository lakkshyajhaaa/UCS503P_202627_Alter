from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

if __package__:
    from .auth_routes import get_optional_current_user, require_admin_user
    from .database import get_db
    from .evaluation import (
        get_latest_evaluation_summary,
        run_dataset_quality_audit,
        run_phase5_evaluation,
    )
    from .ml_pipeline import (
        get_learning_readiness,
        rollback_active_model,
        train_episodic_baseline,
        train_feedback_model,
    )
    from .models import ModelRegistry, User
else:
    from auth_routes import get_optional_current_user, require_admin_user
    from database import get_db
    from evaluation import (
        get_latest_evaluation_summary,
        run_dataset_quality_audit,
        run_phase5_evaluation,
    )
    from ml_pipeline import (
        get_learning_readiness,
        rollback_active_model,
        train_episodic_baseline,
        train_feedback_model,
    )
    from models import ModelRegistry, User

router = APIRouter(tags=["ml_pipeline"])


class TrainRequest(BaseModel):
    target: Literal["episodic", "feedback"] = "episodic"
    force_promote: bool = False
    calibrate: bool = True


class EvaluateRequest(BaseModel):
    promote_best: bool = False
    force_promote: bool = False


class RollbackRequest(BaseModel):
    version: str


@router.get("/ml/status")
def ml_readiness_status(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    return get_learning_readiness(
        db, user_id=current_user.id if current_user else None
    )


@router.get("/ml/models")
def list_registered_models(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
):
    rows = (
        db.query(ModelRegistry)
        .order_by(ModelRegistry.created_at.desc())
        .limit(30)
        .all()
    )
    return [
        {
            "version": r.version,
            "model_type": r.model_type,
            "data_source": r.data_source,
            "dataset_version": r.dataset_version,
            "feature_config": r.feature_config,
            "limitations": r.limitations or [],
            "is_personalized": bool(r.is_personalized),
            "training_samples": r.training_samples,
            "validation_samples": r.validation_samples,
            "metrics": r.metrics,
            "is_active": r.is_active,
            "promoted_at": r.promoted_at.isoformat() if r.promoted_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/ml/evaluation")
def ml_evaluation_summary(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    readiness = get_learning_readiness(
        db, user_id=current_user.id if current_user else None
    )
    latest = get_latest_evaluation_summary(db)
    audit = latest["dataset_audit"] if latest and latest.get("dataset_audit") else run_dataset_quality_audit(db)
    return {
        "readiness": readiness,
        "dataset_audit": audit,
        "latest_evaluation": latest,
        "has_evaluation_run": latest is not None,
    }


@router.post("/ml/evaluate")
def trigger_phase5_evaluation(
    payload: EvaluateRequest = EvaluateRequest(),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
):
    try:
        return run_phase5_evaluation(
            db,
            promote_best=payload.promote_best,
            force_promote=payload.force_promote,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )


@router.post("/ml/train")
def trigger_controlled_training(
    payload: TrainRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
):
    if payload.target == "feedback":
        return train_feedback_model(db, force_promote=payload.force_promote)
    return train_episodic_baseline(
        db,
        force_promote=payload.force_promote,
        calibrate=payload.calibrate,
    )


@router.post("/ml/rollback")
def rollback_model_version(
    payload: RollbackRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
):
    try:
        return rollback_active_model(payload.version, db)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )
