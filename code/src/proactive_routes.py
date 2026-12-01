from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

if __package__:
    from .auth_routes import get_current_user
    from .calendar import (
        CalendarAuthError,
        DuplicateCalendarEventError,
        InvalidTimezoneError,
        TokenRevokedError,
        get_user_calendar_context,
    )
    from .database import get_db
    from .models import User
    from .proactive import (
        generate_proactive_recommendations_and_plan,
        record_recommendation_outcome,
        respond_to_recommendation,
        schedule_recommendation_to_calendar,
    )
    from .reminders import (
        get_scheduler_status,
        sync_reminders_for_user,
        update_reminder_status,
    )
else:
    from auth_routes import get_current_user
    from calendar import (
        CalendarAuthError,
        DuplicateCalendarEventError,
        InvalidTimezoneError,
        TokenRevokedError,
        get_user_calendar_context,
    )
    from database import get_db
    from models import User
    from proactive import (
        generate_proactive_recommendations_and_plan,
        record_recommendation_outcome,
        respond_to_recommendation,
        schedule_recommendation_to_calendar,
    )
    from reminders import (
        get_scheduler_status,
        sync_reminders_for_user,
        update_reminder_status,
    )

router = APIRouter(tags=["proactive_and_reminders"])


class DailyPlanRequest(BaseModel):
    plan_date: Optional[str] = None
    timezone: str = "UTC"
    travel_buffer_min: int = Field(default=15, ge=0, le=60)


class RecommendationResponseRequest(BaseModel):
    action: Literal["accept", "reject", "modify"]
    reason: Optional[str] = None
    modified_start: Optional[str] = None
    modified_duration_min: Optional[int] = Field(default=None, ge=5, le=480)


class RecommendationOutcomeRequest(BaseModel):
    completed: bool
    notes: Optional[str] = None


class ScheduleToCalendarRequest(BaseModel):
    confirmed: bool = False
    allow_duplicate: bool = False


@router.get("/calendar/intelligence")
def calendar_intelligence(
    date: Optional[str] = None,
    timezone: str = "UTC",
    buffer_min: int = 15,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return get_user_calendar_context(
            user_id=current_user.id,
            db=db,
            target_date_str=date,
            timezone_name=timezone,
            buffer_min=buffer_min,
        )
    except InvalidTimezoneError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/proactive/recommendations")
def get_proactive_recommendations(
    date: Optional[str] = None,
    timezone: str = "UTC",
    travel_buffer_min: int = 15,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        plan_bundle = generate_proactive_recommendations_and_plan(
            user_id=current_user.id,
            db=db,
            plan_date_str=date,
            timezone_name=timezone,
            travel_buffer_min=travel_buffer_min,
        )
        sync_reminders_for_user(current_user.id, db, timezone_name=timezone)
        return {
            "plan_date": plan_bundle["plan_date"],
            "timezone": plan_bundle["timezone"],
            "summary": plan_bundle["summary"],
            "recommendations": plan_bundle["recommendations"],
        }
    except InvalidTimezoneError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/proactive/daily-plan")
@router.post("/proactive/daily-plan/generate")
def get_or_generate_daily_plan(
    payload: Optional[DailyPlanRequest] = None,
    date: Optional[str] = None,
    timezone: str = "UTC",
    travel_buffer_min: int = 15,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    target_date = payload.plan_date if payload and payload.plan_date else date
    tz_name = payload.timezone if payload else timezone
    buf = payload.travel_buffer_min if payload else travel_buffer_min
    try:
        plan_bundle = generate_proactive_recommendations_and_plan(
            user_id=current_user.id,
            db=db,
            plan_date_str=target_date,
            timezone_name=tz_name,
            travel_buffer_min=buf,
        )
        sync_reminders_for_user(current_user.id, db, timezone_name=tz_name)
        return plan_bundle
    except InvalidTimezoneError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/proactive/recommendations/{rec_id}/respond")
def respond_recommendation(
    rec_id: str,
    payload: RecommendationResponseRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return respond_to_recommendation(
            user_id=current_user.id,
            rec_id=rec_id,
            action=payload.action,
            db=db,
            reason=payload.reason,
            modified_start=payload.modified_start,
            modified_duration_min=payload.modified_duration_min,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/proactive/recommendations/{rec_id}/outcome")
def verify_recommendation_outcome(
    rec_id: str,
    payload: RecommendationOutcomeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return record_recommendation_outcome(
            user_id=current_user.id,
            rec_id=rec_id,
            completed=payload.completed,
            db=db,
            notes=payload.notes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/proactive/recommendations/{rec_id}/schedule-calendar")
def push_recommendation_to_calendar(
    rec_id: str,
    payload: ScheduleToCalendarRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return schedule_recommendation_to_calendar(
            user_id=current_user.id,
            rec_id=rec_id,
            confirmed=payload.confirmed,
            db=db,
            allow_duplicate=payload.allow_duplicate,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except DuplicateCalendarEventError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except TokenRevokedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except (ValueError, CalendarAuthError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/reminders")
def get_reminders(
    refresh: bool = True,
    timezone: str = "UTC",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        if refresh:
            reminders = sync_reminders_for_user(
                current_user.id, db, timezone_name=timezone
            )
        else:
            from .models import ProactiveReminder as _PR
            from .reminders import _serialize_reminder

            rows = (
                db.query(_PR)
                .filter(_PR.user_id == current_user.id)
                .order_by(_PR.due_at.asc())
                .all()
            )
            reminders = [_serialize_reminder(r) for r in rows]
        return {"reminders": reminders, "scheduler": get_scheduler_status()}
    except InvalidTimezoneError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/reminders/status")
def reminders_scheduler_status(
    current_user: User = Depends(get_current_user),
):
    return get_scheduler_status()


@router.post("/reminders/{reminder_id}/acknowledge")
def acknowledge_reminder(
    reminder_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return update_reminder_status(current_user.id, reminder_id, "acknowledged", db)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/reminders/{reminder_id}/dismiss")
def dismiss_reminder(
    reminder_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return update_reminder_status(current_user.id, reminder_id, "dismissed", db)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
