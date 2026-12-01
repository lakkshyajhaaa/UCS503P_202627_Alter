from datetime import datetime, timezone
import hashlib
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

if __package__:
    from .auth_routes import get_current_user
    from .database import get_db
    from .embeddings import cosine_similarity, encode_texts
    from .models import Feedback, PredictionRecord, User
    from .profiling import build_or_update_user_profile, get_user_profile
else:
    from auth_routes import get_current_user
    from database import get_db
    from embeddings import cosine_similarity, encode_texts
    from models import Feedback, PredictionRecord, User
    from profiling import build_or_update_user_profile, get_user_profile

router = APIRouter(tags=["feedback_and_profile"])


class FeedbackRequest(BaseModel):
    scenario: str = Field(..., min_length=1)
    prediction: str = Field(..., min_length=1)
    chosen_action: str = Field(..., min_length=1)
    reason: Optional[str] = None
    outcome: Optional[str] = None
    correct: bool = True
    prediction_id: Optional[str] = None
    actual_label: Optional[int] = Field(default=None, ge=0, le=1)


class OutcomeRequest(BaseModel):
    actual_outcome: str = Field(..., min_length=1)
    actual_label: Optional[int] = Field(default=None, ge=0, le=1)
    notes: Optional[str] = None


def _compute_dedup_hash(
    user_id: str, scenario: str, chosen_action: str, correct: bool
) -> str:
    norm_s = " ".join(scenario.strip().lower().split())
    norm_a = " ".join(chosen_action.strip().lower().split())
    raw = f"{user_id}|{norm_s}|{norm_a}|{bool(correct)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@router.post("/feedback", status_code=status.HTTP_201_CREATED)
def submit_feedback(
    payload: FeedbackRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    dedup_hash = _compute_dedup_hash(
        current_user.id,
        payload.scenario,
        payload.chosen_action,
        payload.correct,
    )

    if payload.prediction_id:
        existing_for_pred = (
            db.query(Feedback)
            .filter(
                Feedback.user_id == current_user.id,
                Feedback.prediction_id == payload.prediction_id,
            )
            .first()
        )
        if existing_for_pred is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Feedback has already been recorded for this prediction_id.",
            )

    existing_dup = (
        db.query(Feedback)
        .filter(
            Feedback.user_id == current_user.id,
            Feedback.dedup_hash == dedup_hash,
        )
        .first()
    )
    if existing_dup is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate feedback detected and rejected.",
        )

    # Check if prediction_id exists and belongs to current_user
    pred_record: Optional[PredictionRecord] = None
    if payload.prediction_id:
        pred_record = (
            db.query(PredictionRecord)
            .filter(
                PredictionRecord.id == payload.prediction_id,
                PredictionRecord.user_id == current_user.id,
            )
            .first()
        )
        if pred_record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced prediction_id not found for this user.",
            )

    # Detect contradictory feedback against prior submissions by this user
    contradiction_detected = False
    prior_rows = (
        db.query(Feedback)
        .filter(Feedback.user_id == current_user.id)
        .order_by(Feedback.timestamp.desc())
        .limit(50)
        .all()
    )
    if prior_rows:
        vecs, _, _ = encode_texts([payload.scenario] + [r.scenario for r in prior_rows])
        new_vec = vecs[0]
        for prev, prev_vec in zip(prior_rows, vecs[1:]):
            if cosine_similarity(new_vec, prev_vec) >= 0.70 and (
                bool(prev.correct) != bool(payload.correct)
                or prev.chosen_action.strip().lower() != payload.chosen_action.strip().lower()
            ):
                contradiction_detected = True
                break

    fb = Feedback(
        user_id=current_user.id,
        prediction_id=payload.prediction_id,
        scenario=payload.scenario,
        prediction=payload.prediction,
        chosen_action=payload.chosen_action,
        reason=payload.reason,
        outcome=payload.outcome,
        correct=payload.correct,
        dedup_hash=dedup_hash,
        weight=1.0,
    )
    db.add(fb)

    if pred_record is not None:
        pred_record.actual_outcome = payload.outcome or payload.chosen_action
        pred_record.actual_label = (
            payload.actual_label
            if payload.actual_label is not None
            else (1 if payload.correct else 0)
        )
        pred_record.outcome_verified = True
        pred_record.outcome_recorded_at = datetime.now(timezone.utc).replace(tzinfo=None)

    db.commit()
    db.refresh(fb)

    profile = build_or_update_user_profile(current_user.id, db)

    return {
        "msg": "feedback recorded",
        "feedback_id": fb.id,
        "user_id": fb.user_id,
        "prediction_id": fb.prediction_id,
        "contradiction_detected": contradiction_detected,
        "profile_updated": True,
        "feedback_counts": {
            "positive": profile["positive_feedback_count"],
            "negative": profile["negative_feedback_count"],
        },
    }


@router.get("/feedback")
def list_feedback(
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    clamped = max(1, min(int(limit or 50), 200))
    rows = (
        db.query(Feedback)
        .filter(Feedback.user_id == current_user.id)
        .order_by(Feedback.timestamp.desc())
        .limit(clamped)
        .all()
    )
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "prediction_id": r.prediction_id,
            "scenario": r.scenario,
            "prediction": r.prediction,
            "chosen_action": r.chosen_action,
            "reason": r.reason,
            "outcome": r.outcome,
            "correct": r.correct,
            "weight": r.weight,
            "timestamp": r.timestamp,
        }
        for r in rows
    ]


@router.post("/predictions/{prediction_id}/outcome")
def record_prediction_outcome(
    prediction_id: str,
    payload: OutcomeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    pred = (
        db.query(PredictionRecord)
        .filter(
            PredictionRecord.id == prediction_id,
            PredictionRecord.user_id == current_user.id,
        )
        .first()
    )
    if pred is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Prediction record not found for current user.",
        )

    pred.actual_outcome = payload.actual_outcome
    if payload.actual_label is not None:
        pred.actual_label = payload.actual_label
    pred.outcome_verified = True
    pred.outcome_recorded_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(pred)

    profile = build_or_update_user_profile(current_user.id, db)

    return {
        "status": "outcome_recorded",
        "prediction_id": pred.id,
        "actual_outcome": pred.actual_outcome,
        "actual_label": pred.actual_label,
        "outcome_verified": pred.outcome_verified,
        "verified_outcome_count": profile["verified_outcome_count"],
    }


@router.get("/predictions/history")
def list_prediction_history(
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = (
        db.query(PredictionRecord)
        .filter(PredictionRecord.user_id == current_user.id)
        .order_by(PredictionRecord.created_at.desc())
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return [
        {
            "prediction_id": r.id,
            "scenario": r.scenario,
            "predicted_action": r.predicted_action,
            "predicted_label": r.predicted_label,
            "heuristic_confidence": r.heuristic_confidence,
            "model_probability": r.model_probability,
            "model_version": r.model_version,
            "actual_outcome": r.actual_outcome,
            "actual_label": r.actual_label,
            "outcome_verified": r.outcome_verified,
            "outcome_recorded_at": r.outcome_recorded_at,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.get("/profile")
def read_user_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return get_user_profile(current_user.id, db)


@router.post("/profile/refresh")
def refresh_user_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return build_or_update_user_profile(current_user.id, db)
