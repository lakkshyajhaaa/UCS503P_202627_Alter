from datetime import datetime, timedelta, timezone
import hashlib
import os
import tempfile
from threading import Event, Lock, Thread
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

if __package__:
    from .calendar import get_user_calendar_context, parse_event_datetime
    from .config import DISABLE_BACKGROUND_SCHEDULER, REMINDER_POLL_INTERVAL_SECONDS
    from .database import SessionLocal
    from .models import ProactiveRecommendation, ProactiveReminder, User
else:
    from calendar import get_user_calendar_context, parse_event_datetime
    from config import DISABLE_BACKGROUND_SCHEDULER, REMINDER_POLL_INTERVAL_SECONDS
    from database import SessionLocal
    from models import ProactiveRecommendation, ProactiveReminder, User

_scheduler_lock = Lock()
_scheduler_stop_event: Optional[Event] = None
_scheduler_thread: Optional[Thread] = None
_scheduler_running: bool = False
_last_tick_at: Optional[datetime] = None
_file_lock_handle: Any = None
_LOCK_PATH = os.path.join(tempfile.gettempdir(), "alter_phase4_reminder_scheduler.lock")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _reminder_dedup_key(user_id: str, reminder_type: str, subject: str, date_tag: str) -> str:
    raw = f"{user_id}|{reminder_type}|{subject}|{date_tag}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _serialize_reminder(r: ProactiveReminder) -> Dict[str, Any]:
    return {
        "id": r.id,
        "user_id": r.user_id,
        "reminder_type": r.reminder_type,
        "title": r.title,
        "message": r.message,
        "due_at": r.due_at.isoformat() if r.due_at else None,
        "priority": r.priority,
        "status": r.status,
        "related_recommendation_id": r.related_recommendation_id,
        "requires_confirmation": r.requires_confirmation,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _upsert_reminder(
    db: Session,
    user_id: str,
    reminder_type: str,
    title: str,
    message: str,
    due_at: datetime,
    priority: str,
    date_tag: str,
    related_recommendation_id: Optional[str] = None,
    requires_confirmation: bool = False,
) -> ProactiveReminder:
    d_key = _reminder_dedup_key(user_id, reminder_type, title, date_tag)
    existing = (
        db.query(ProactiveReminder)
        .filter(
            ProactiveReminder.user_id == user_id,
            ProactiveReminder.dedup_key == d_key,
        )
        .first()
    )
    if existing is not None:
        return existing

    rem = ProactiveReminder(
        user_id=user_id,
        reminder_type=reminder_type,
        title=title,
        message=message,
        due_at=due_at,
        priority=priority,
        status="pending",
        related_recommendation_id=related_recommendation_id,
        requires_confirmation=requires_confirmation,
        dedup_key=d_key,
    )
    db.add(rem)
    db.flush()
    return rem


def sync_reminders_for_user(
    user_id: str,
    db: Session,
    timezone_name: str = "UTC",
) -> List[Dict[str, Any]]:
    now = _utcnow()
    cal_ctx = get_user_calendar_context(
        user_id=user_id, db=db, timezone_name=timezone_name
    )
    date_tag = cal_ctx["date"]

    # 1. Upcoming commitment reminders (events within next 24h)
    for ev in cal_ctx.get("upcoming_events", []):
        try:
            ev_dt = parse_event_datetime(ev["start"], timezone_name).astimezone(
                timezone.utc
            ).replace(tzinfo=None)
            if ev_dt >= now - timedelta(minutes=15) and ev_dt <= now + timedelta(hours=24):
                _upsert_reminder(
                    db=db,
                    user_id=user_id,
                    reminder_type="upcoming_commitment",
                    title=f"Upcoming: {ev['summary']}",
                    message=f"Scheduled commitment '{ev['summary']}' starts at {ev['start']}.",
                    due_at=max(now, ev_dt - timedelta(minutes=15)),
                    priority="medium",
                    date_tag=f"{date_tag}:{ev['start']}",
                )
        except Exception:
            continue

    # 2. Schedule conflict reminders
    for conflict in cal_ctx.get("conflicts", []):
        _upsert_reminder(
            db=db,
            user_id=user_id,
            reminder_type="schedule_conflict",
            title=f"Conflict: {conflict['event_a']} & {conflict['event_b']}",
            message=f"{conflict['overlap_minutes']}-minute overlap detected. Consider rescheduling '{conflict['movable_event']}'.",
            due_at=now,
            priority="high",
            date_tag=date_tag,
            requires_confirmation=True,
        )

    # 3, 4, 5. Pending recommendations, potential miss alerts, confirmation reminders
    # Include today and upcoming planned dates so future plans also surface reminders.
    recs = (
        db.query(ProactiveRecommendation)
        .filter(
            ProactiveRecommendation.user_id == user_id,
            ProactiveRecommendation.plan_date >= date_tag,
        )
        .all()
    )
    for rec in recs:
        rec_date_tag = rec.plan_date or date_tag
        if rec.status == "pending":
            is_miss = rec.recommendation_type == "missed_activity_risk" or bool(
                (rec.calendar_context or {}).get("likely_to_miss")
            )
            r_type = "potential_miss" if is_miss else "pending_recommendation"
            _upsert_reminder(
                db=db,
                user_id=user_id,
                reminder_type=r_type,
                title=f"Review: {rec.title}",
                message=f"{rec.suggested_action} ({rec.reason})",
                due_at=now,
                priority=rec.priority,
                date_tag=rec_date_tag,
                related_recommendation_id=rec.id,
                requires_confirmation=True,
            )
        elif rec.status in {"accepted", "modified"} and not rec.outcome_verified:
            _upsert_reminder(
                db=db,
                user_id=user_id,
                reminder_type="confirmation_required",
                title=f"Confirm Outcome: {rec.title}",
                message="You accepted this recommendation; please confirm actual completion or push to calendar.",
                due_at=now + timedelta(minutes=rec.estimated_duration_min),
                priority="medium",
                date_tag=f"{rec_date_tag}:{rec.id}",
                related_recommendation_id=rec.id,
                requires_confirmation=True,
            )

    db.commit()
    rows = (
        db.query(ProactiveReminder)
        .filter(ProactiveReminder.user_id == user_id)
        .order_by(ProactiveReminder.due_at.asc(), ProactiveReminder.created_at.desc())
        .all()
    )
    return [_serialize_reminder(r) for r in rows]


def update_reminder_status(
    user_id: str, reminder_id: str, new_status: str, db: Session
) -> Dict[str, Any]:
    rem = (
        db.query(ProactiveReminder)
        .filter(
            ProactiveReminder.id == reminder_id,
            ProactiveReminder.user_id == user_id,
        )
        .first()
    )
    if rem is None:
        raise LookupError("Reminder not found for current user.")
    rem.status = new_status
    rem.updated_at = _utcnow()
    db.commit()
    db.refresh(rem)
    return _serialize_reminder(rem)


def run_scheduler_tick() -> int:
    global _last_tick_at
    db = SessionLocal()
    processed_users = 0
    try:
        users = db.query(User).all()
        for user in users:
            sync_reminders_for_user(user.id, db)
            processed_users += 1
        _last_tick_at = _utcnow()
    finally:
        db.close()
    return processed_users


def _acquire_process_lock() -> bool:
    global _file_lock_handle
    try:
        handle = open(_LOCK_PATH, "w")
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _file_lock_handle = handle
        return True
    except Exception:
        return False


def _release_process_lock() -> None:
    global _file_lock_handle
    if _file_lock_handle is not None:
        try:
            if os.name == "nt":
                import msvcrt

                _file_lock_handle.seek(0)
                msvcrt.locking(_file_lock_handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(_file_lock_handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            _file_lock_handle.close()
        except Exception:
            pass
        _file_lock_handle = None


def _scheduler_loop(stop_event: Event, interval_seconds: int) -> None:
    while not stop_event.is_set():
        try:
            run_scheduler_tick()
        except Exception:
            pass
        stop_event.wait(max(5, interval_seconds))


def start_reminder_scheduler() -> bool:
    global _scheduler_stop_event, _scheduler_thread, _scheduler_running
    if DISABLE_BACKGROUND_SCHEDULER:
        return False
    with _scheduler_lock:
        if _scheduler_running and _scheduler_thread and _scheduler_thread.is_alive():
            return False
        if not _acquire_process_lock():
            return False
        _scheduler_stop_event = Event()
        _scheduler_thread = Thread(
            target=_scheduler_loop,
            args=(_scheduler_stop_event, REMINDER_POLL_INTERVAL_SECONDS),
            daemon=True,
            name="alter-local-reminder-scheduler",
        )
        _scheduler_running = True
        _scheduler_thread.start()
        return True


def stop_reminder_scheduler() -> None:
    global _scheduler_stop_event, _scheduler_thread, _scheduler_running
    with _scheduler_lock:
        if _scheduler_stop_event is not None:
            _scheduler_stop_event.set()
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            _scheduler_thread.join(timeout=2.0)
        _scheduler_running = False
        _scheduler_stop_event = None
        _scheduler_thread = None
        _release_process_lock()


def get_scheduler_status() -> Dict[str, Any]:
    return {
        "scheduler_running": bool(
            _scheduler_running and _scheduler_thread and _scheduler_thread.is_alive()
        ),
        "pid": os.getpid(),
        "interval_seconds": REMINDER_POLL_INTERVAL_SECONDS,
        "last_tick_at": _last_tick_at.isoformat() if _last_tick_at else None,
        "notice": "Local reminder evaluation runs only while the FastAPI application process is active.",
    }
