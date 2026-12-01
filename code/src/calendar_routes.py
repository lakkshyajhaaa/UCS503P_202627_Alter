from datetime import datetime, timedelta, timezone
import hmac
import secrets
from typing import Optional
from urllib.parse import quote
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

if __package__:
    from .auth_routes import get_current_user
    from .calendar import (
        CalendarAuthError,
        CalendarConfigError,
        DuplicateCalendarEventError,
        InvalidTimezoneError,
        TokenRevokedError,
        build_google_auth_url,
        create_calendar_event,
        disconnect_calendar,
        exchange_code_for_tokens,
        store_user_tokens,
        sync_calendar_events,
    )
    from .config import JWT_ALGORITHM, JWT_SECRET, OAUTH_COOKIE_SECURE
    from .database import get_db
    from .models import OAuthState, OAuthToken, User
else:
    from auth_routes import get_current_user
    from calendar import (
        CalendarAuthError,
        CalendarConfigError,
        DuplicateCalendarEventError,
        InvalidTimezoneError,
        TokenRevokedError,
        build_google_auth_url,
        create_calendar_event,
        disconnect_calendar,
        exchange_code_for_tokens,
        store_user_tokens,
        sync_calendar_events,
    )
    from config import JWT_ALGORITHM, JWT_SECRET, OAUTH_COOKIE_SECURE
    from database import get_db
    from models import OAuthState, OAuthToken, User

router = APIRouter(tags=["calendar"])

OAUTH_STATE_COOKIE = "oauth_state_nonce"


class CreateEventRequest(BaseModel):
    summary: str = Field(..., min_length=1, max_length=255)
    start_time: str = Field(..., min_length=4)
    end_time: str = Field(..., min_length=4)
    description: Optional[str] = None
    timezone: str = "UTC"
    confirmed: bool = False
    allow_duplicate: bool = False


class AutoSyncPreferenceRequest(BaseModel):
    auto_sync_enabled: bool


def _wants_html(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return "text/html" in accept


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _store_oauth_state_db(db: Session, nonce: str, user_id: str, ttl_seconds: int = 600) -> None:
    now = _utcnow_naive()
    # Prune stale consumed/expired states opportunistically
    db.query(OAuthState).filter(OAuthState.expires_at < now).delete(synchronize_session=False)
    row = OAuthState(
        nonce=nonce,
        user_id=user_id,
        expires_at=now + timedelta(seconds=ttl_seconds),
        consumed_at=None,
    )
    db.add(row)
    db.commit()


def _consume_oauth_state_db(db: Session, nonce: str) -> Optional[str]:
    now = _utcnow_naive()
    row = db.query(OAuthState).filter(OAuthState.nonce == nonce).first()
    if row is None or row.consumed_at is not None or row.expires_at <= now:
        return None
    row.consumed_at = now
    db.commit()
    return row.user_id


@router.get("/auth/google")
def start_google_oauth(
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    nonce = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    state_payload = {
        "sub": current_user.id,
        "nonce": nonce,
        "purpose": "google_oauth",
        "iat": now,
        "exp": now + timedelta(minutes=10),
    }
    state_token = jwt.encode(state_payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    _store_oauth_state_db(db, nonce, current_user.id)

    try:
        auth_url = build_google_auth_url(state=state_token)
    except CalendarConfigError as exc:
        _consume_oauth_state_db(db, nonce)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )

    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=nonce,
        httponly=True,
        samesite="lax",
        secure=OAUTH_COOKIE_SECURE,
        max_age=600,
        path="/",
    )
    return {"auth_url": auth_url, "state": state_token}


@router.get("/auth/google/callback")
def google_oauth_callback(
    request: Request,
    response: Response,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
):
    if error:
        if _wants_html(request):
            redirect = RedirectResponse(
                url=f"/app/settings/account/index.html?calendar=error&reason={quote(error)}",
                status_code=status.HTTP_302_FOUND,
            )
            redirect.delete_cookie(OAUTH_STATE_COOKIE, path="/")
            return redirect
        response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Google OAuth returned error: {error}",
        )

    cookie_nonce = request.cookies.get(OAUTH_STATE_COOKIE)
    if not state or not cookie_nonce or not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required OAuth state, cookie, or authorization code.",
        )

    try:
        payload = jwt.decode(state, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state token.",
        )

    if payload.get("purpose") != "google_oauth":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state purpose.",
        )

    token_nonce = payload.get("nonce")
    user_id = payload.get("sub")
    if not token_nonce or not user_id or not hmac.compare_digest(cookie_nonce, token_nonce):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth state mismatch.",
        )

    expected_user_id = _consume_oauth_state_db(db, token_nonce)
    if not expected_user_id or not hmac.compare_digest(expected_user_id, user_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth state expired or already consumed.",
        )

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user for OAuth flow no longer exists.",
        )

    try:
        token_data = exchange_code_for_tokens(code)
        store_user_tokens(user.id, token_data, db)
    except CalendarConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )
    except CalendarAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    sync_error: Optional[str] = None
    events_count = 0
    try:
        sync_result = sync_calendar_events(user.id, db, force_refresh=True)
        events_count = sync_result.get("count", 0)
    except Exception as exc:
        sync_error = str(exc)

    if _wants_html(request):
        target = f"/app/settings/account/index.html?calendar=connected&synced={events_count}"
        if sync_error:
            target += f"&sync_warning={quote(sync_error)}"
        redirect = RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        redirect.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        return redirect

    response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
    return {
        "status": "connected",
        "user_id": user.id,
        "auto_synced": sync_error is None,
        "events_count": events_count,
        "sync_warning": sync_error,
    }


@router.get("/calendar/status")
def calendar_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == current_user.id, OAuthToken.provider == "google")
        .first()
    )
    if not token:
        return {
            "connected": False,
            "provider": "google",
            "auto_sync_enabled": False,
            "last_synced_at": None,
            "expires_at": None,
        }
    return {
        "connected": True,
        "provider": token.provider,
        "auto_sync_enabled": token.auto_sync_enabled,
        "last_synced_at": (
            token.last_synced_at.isoformat() if token.last_synced_at else None
        ),
        "expires_at": token.expires_at.isoformat() if token.expires_at else None,
    }


@router.patch("/calendar/preferences")
def update_calendar_preferences(
    payload: AutoSyncPreferenceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == current_user.id, OAuthToken.provider == "google")
        .first()
    )
    if not token:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Google Calendar is not connected.",
        )
    token.auto_sync_enabled = payload.auto_sync_enabled
    db.commit()
    return {"auto_sync_enabled": token.auto_sync_enabled}


@router.get("/calendar/events")
def get_calendar_events(
    force_refresh: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return sync_calendar_events(
            current_user.id, db, force_refresh=force_refresh
        )
    except TokenRevokedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except CalendarAuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/calendar/sync")
def sync_calendar_now(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return sync_calendar_events(current_user.id, db, force_refresh=True)
    except TokenRevokedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except CalendarAuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/calendar/events", status_code=status.HTTP_201_CREATED)
def add_calendar_event(
    payload: CreateEventRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not payload.confirmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit user confirmation (confirmed=true) is required before creating calendar events.",
        )
    try:
        event = create_calendar_event(
            user_id=current_user.id,
            db=db,
            summary=payload.summary,
            start_time=payload.start_time,
            end_time=payload.end_time,
            description=payload.description,
            timezone_name=payload.timezone,
            allow_duplicate=payload.allow_duplicate,
        )
        return {"status": "created", "event": event}
    except DuplicateCalendarEventError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidTimezoneError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except TokenRevokedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except CalendarAuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/calendar/disconnect")
@router.delete("/calendar/disconnect")
def disconnect_google_calendar(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return disconnect_calendar(current_user.id, db)
