from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import httpx
from sqlalchemy.orm import Session

if __package__:
    from .cache import get_cached_events, invalidate_user_cache, set_cached_events
    from .config import (
        GOOGLE_CLIENT_ID,
        GOOGLE_CLIENT_SECRET,
        GOOGLE_REDIRECT_URI,
        get_fernet,
    )
    from .models import OAuthToken
else:
    from cache import get_cached_events, invalidate_user_cache, set_cached_events
    from config import (
        GOOGLE_CLIENT_ID,
        GOOGLE_CLIENT_SECRET,
        GOOGLE_REDIRECT_URI,
        get_fernet,
    )
    from models import OAuthToken

GOOGLE_CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


class CalendarConfigError(Exception):
    """Raised when Google OAuth client credentials are not configured."""


class CalendarAuthError(Exception):
    """Raised when calendar authentication or token exchange fails."""


class TokenRevokedError(CalendarAuthError):
    """Raised when a Google refresh token has been revoked or expired."""


class DuplicateCalendarEventError(CalendarAuthError):
    """Raised when an identical or overlapping duplicate event already exists."""


class InvalidTimezoneError(ValueError):
    """Raised when an invalid IANA timezone name is supplied."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def encrypt_token(token: str) -> bytes:
    if not token:
        raise ValueError("Cannot encrypt an empty token.")
    return get_fernet().encrypt(token.encode("utf-8"))


def decrypt_token(encrypted_token: bytes) -> str:
    if not encrypted_token:
        raise ValueError("Cannot decrypt empty bytes.")
    return get_fernet().decrypt(encrypted_token).decode("utf-8")


def build_google_auth_url(state: str, redirect_uri: Optional[str] = None) -> str:
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        raise CalendarConfigError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are not configured in environment variables."
        )
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri or GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(GOOGLE_CALENDAR_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code_for_tokens(
    code: str, redirect_uri: Optional[str] = None
) -> Dict[str, Any]:
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        raise CalendarConfigError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be configured."
        )

    payload = {
        "code": code,
        "client_id": GOOGLE_CLIENT_ID,
        "client_secret": GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri or GOOGLE_REDIRECT_URI,
        "grant_type": "authorization_code",
    }
    response = httpx.post(GOOGLE_TOKEN_URL, data=payload, timeout=15.0)
    if response.status_code != 200:
        raise CalendarAuthError(
            f"Google token exchange failed ({response.status_code}): {response.text}"
        )
    data = response.json()
    if "access_token" not in data:
        raise CalendarAuthError("Google token response did not include access_token.")
    return data


def store_user_tokens(
    user_id: str, token_data: Dict[str, Any], db: Session
) -> OAuthToken:
    access_token = token_data["access_token"]
    refresh_token = token_data.get("refresh_token")
    expires_in = int(token_data.get("expires_in", 3600))
    expires_at = _utcnow() + timedelta(seconds=expires_in)
    scope = token_data.get("scope", " ".join(GOOGLE_CALENDAR_SCOPES))

    existing = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )

    encrypted_access = encrypt_token(access_token)
    encrypted_refresh = (
        encrypt_token(refresh_token)
        if refresh_token
        else (existing.encrypted_refresh_token if existing else None)
    )

    if existing:
        existing.encrypted_access_token = encrypted_access
        if encrypted_refresh is not None:
            existing.encrypted_refresh_token = encrypted_refresh
        existing.scope = scope
        existing.expires_at = expires_at
        existing.updated_at = _utcnow()
        record = existing
    else:
        record = OAuthToken(
            user_id=user_id,
            provider="google",
            encrypted_access_token=encrypted_access,
            encrypted_refresh_token=encrypted_refresh,
            scope=scope,
            auto_sync_enabled=True,
            expires_at=expires_at,
        )
        db.add(record)

    db.commit()
    db.refresh(record)
    invalidate_user_cache(user_id)
    return record


def refresh_access_token(oauth_token: OAuthToken, db: Session) -> str:
    if not oauth_token.encrypted_refresh_token:
        raise TokenRevokedError(
            "No refresh token stored; please reconnect Google Calendar."
        )
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        raise CalendarConfigError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be configured."
        )

    refresh_token = decrypt_token(oauth_token.encrypted_refresh_token)
    response = httpx.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=15.0,
    )
    if response.status_code != 200:
        body_lower = response.text.lower()
        if "invalid_grant" in body_lower or response.status_code in (400, 401):
            raise TokenRevokedError(
                "Google Calendar authorization expired or was revoked. Please reconnect."
            )
        raise CalendarAuthError(
            f"Failed to refresh Google access token ({response.status_code})."
        )

    data = response.json()
    new_access_token = data.get("access_token")
    if not new_access_token:
        raise CalendarAuthError("Refresh response did not contain access_token.")

    oauth_token.encrypted_access_token = encrypt_token(new_access_token)
    if data.get("refresh_token"):
        oauth_token.encrypted_refresh_token = encrypt_token(data["refresh_token"])
    expires_in = int(data.get("expires_in", 3600))
    oauth_token.expires_at = _utcnow() + timedelta(seconds=expires_in)
    oauth_token.updated_at = _utcnow()
    db.commit()
    db.refresh(oauth_token)
    return new_access_token


def get_valid_access_token(user_id: str, db: Session) -> Tuple[str, OAuthToken]:
    oauth_token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )
    if not oauth_token:
        raise CalendarAuthError("Google Calendar is not connected for this user.")

    now = _utcnow()
    if oauth_token.expires_at is None or oauth_token.expires_at <= now + timedelta(
        seconds=60
    ):
        access_token = refresh_access_token(oauth_token, db)
    else:
        access_token = decrypt_token(oauth_token.encrypted_access_token)
    return access_token, oauth_token


def _normalize_event(item: Dict[str, Any]) -> Dict[str, Any]:
    start_obj = item.get("start") or {}
    end_obj = item.get("end") or {}
    return {
        "id": item.get("id"),
        "summary": item.get("summary", "(No title)"),
        "description": item.get("description"),
        "start": start_obj.get("dateTime") or start_obj.get("date"),
        "end": end_obj.get("dateTime") or end_obj.get("date"),
        "status": item.get("status", "confirmed"),
        "html_link": item.get("htmlLink"),
    }


def sync_calendar_events(
    user_id: str,
    db: Session,
    force_refresh: bool = False,
    max_results: int = 25,
) -> Dict[str, Any]:
    oauth_token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )
    if not oauth_token:
        raise CalendarAuthError("Google Calendar is not connected for this user.")

    if not force_refresh:
        cached = get_cached_events(user_id)
        if cached is not None:
            return {
                "events": cached,
                "count": len(cached),
                "cached": True,
                "last_synced_at": (
                    oauth_token.last_synced_at.isoformat()
                    if oauth_token.last_synced_at
                    else None
                ),
            }

    access_token, oauth_token = get_valid_access_token(user_id, db)
    time_min = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    params = {
        "singleEvents": "true",
        "orderBy": "startTime",
        "timeMin": time_min,
        "maxResults": max_results,
    }

    response = httpx.get(
        GOOGLE_EVENTS_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        params=params,
        timeout=15.0,
    )
    if response.status_code == 401:
        access_token = refresh_access_token(oauth_token, db)
        response = httpx.get(
            GOOGLE_EVENTS_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
            timeout=15.0,
        )

    if response.status_code != 200:
        raise CalendarAuthError(
            f"Google Calendar sync failed ({response.status_code}): {response.text}"
        )

    items = response.json().get("items", [])
    events = [_normalize_event(item) for item in items]

    oauth_token.last_synced_at = _utcnow()
    oauth_token.updated_at = _utcnow()
    db.commit()
    db.refresh(oauth_token)

    set_cached_events(user_id, events)
    return {
        "events": events,
        "count": len(events),
        "cached": False,
        "last_synced_at": oauth_token.last_synced_at.isoformat(),
    }


def create_calendar_event(
    user_id: str,
    db: Session,
    summary: str,
    start_time: str,
    end_time: str,
    description: Optional[str] = None,
    timezone_name: str = "UTC",
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    tz = validate_timezone(timezone_name)
    if not allow_duplicate:
        existing_events = get_cached_events(user_id) or []
        req_start = parse_event_datetime(start_time, tz.key)
        norm_summary = " ".join(summary.strip().lower().split())
        for ev in existing_events:
            ev_summary = " ".join(str(ev.get("summary", "")).strip().lower().split())
            if ev_summary == norm_summary and ev.get("start"):
                try:
                    ev_start = parse_event_datetime(ev["start"], tz.key)
                    if abs((ev_start - req_start).total_seconds()) <= 300:
                        raise DuplicateCalendarEventError(
                            f"Duplicate calendar event detected for '{summary}' near {start_time}."
                        )
                except DuplicateCalendarEventError:
                    raise
                except Exception:
                    continue

    access_token, oauth_token = get_valid_access_token(user_id, db)
    body: Dict[str, Any] = {
        "summary": summary,
        "start": {"dateTime": start_time, "timeZone": tz.key},
        "end": {"dateTime": end_time, "timeZone": tz.key},
    }
    if description:
        body["description"] = description

    response = httpx.post(
        GOOGLE_EVENTS_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        json=body,
        timeout=15.0,
    )
    if response.status_code == 401:
        access_token = refresh_access_token(oauth_token, db)
        response = httpx.post(
            GOOGLE_EVENTS_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            json=body,
            timeout=15.0,
        )

    if response.status_code not in (200, 201):
        raise CalendarAuthError(
            f"Failed to create Google Calendar event ({response.status_code}): {response.text}"
        )

    invalidate_user_cache(user_id)
    return _normalize_event(response.json())


def validate_timezone(timezone_name: Optional[str]) -> ZoneInfo:
    name = (timezone_name or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise InvalidTimezoneError(f"Unsupported timezone: '{name}'.") from exc


def parse_event_datetime(dt_str: str, timezone_name: str = "UTC") -> datetime:
    tz = validate_timezone(timezone_name)
    raw = (dt_str or "").strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        d = date.fromisoformat(raw)
        return datetime.combine(d, time(0, 0), tzinfo=tz)
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def analyze_calendar_schedule(
    events: List[Dict[str, Any]],
    target_date_str: Optional[str] = None,
    timezone_name: str = "UTC",
    day_start_hour: int = 7,
    day_end_hour: int = 22,
    buffer_min: int = 15,
) -> Dict[str, Any]:
    """
    Time-zone-aware schedule intelligence:
    - Summarizes upcoming events for `target_date_str`
    - Detects overlapping scheduling conflicts
    - Computes available free slots respecting buffers
    - Suggests alternative rescheduling slots for conflicting events
    """
    tz = validate_timezone(timezone_name)
    now_local = datetime.now(tz)
    target_date = (
        date.fromisoformat(target_date_str) if target_date_str else now_local.date()
    )
    window_start = datetime.combine(target_date, time(day_start_hour, 0), tzinfo=tz)
    window_end = datetime.combine(target_date, time(day_end_hour, 0), tzinfo=tz)

    parsed_events: List[Dict[str, Any]] = []
    for ev in events or []:
        s_raw = ev.get("start")
        if not s_raw:
            continue
        try:
            s_dt = parse_event_datetime(str(s_raw), tz.key)
            e_raw = ev.get("end")
            if e_raw:
                e_dt = parse_event_datetime(str(e_raw), tz.key)
            else:
                e_dt = s_dt + timedelta(hours=1)
            if e_dt <= window_start or s_dt >= window_end:
                continue
            parsed_events.append(
                {
                    "id": ev.get("id"),
                    "summary": ev.get("summary", "(No title)"),
                    "start_dt": max(s_dt, window_start),
                    "end_dt": min(e_dt, window_end),
                    "start": s_dt.isoformat(),
                    "end": e_dt.isoformat(),
                    "duration_min": max(1, int((e_dt - s_dt).total_seconds() // 60)),
                    "status": ev.get("status", "confirmed"),
                }
            )
        except Exception:
            continue

    parsed_events.sort(key=lambda item: (item["start_dt"], item["end_dt"]))

    conflicts: List[Dict[str, Any]] = []
    for i in range(len(parsed_events)):
        a = parsed_events[i]
        for j in range(i + 1, len(parsed_events)):
            b = parsed_events[j]
            if b["start_dt"] < a["end_dt"]:
                overlap_end = min(a["end_dt"], b["end_dt"])
                overlap_min = max(1, int((overlap_end - b["start_dt"]).total_seconds() // 60))
                conflicts.append(
                    {
                        "event_a": a["summary"],
                        "event_b": b["summary"],
                        "overlap_start": b["start_dt"].isoformat(),
                        "overlap_end": overlap_end.isoformat(),
                        "overlap_minutes": overlap_min,
                        "movable_event": b["summary"],
                        "movable_duration_min": b["duration_min"],
                    }
                )
            else:
                break

    # Merge busy intervals + optional buffer to find safe free slots
    busy_intervals: List[Tuple[datetime, datetime]] = []
    buf = timedelta(minutes=max(0, int(buffer_min)))
    for ev in parsed_events:
        b_start = max(window_start, ev["start_dt"] - buf)
        b_end = min(window_end, ev["end_dt"] + buf)
        if not busy_intervals or b_start > busy_intervals[-1][1]:
            busy_intervals.append((b_start, b_end))
        else:
            prev_s, prev_e = busy_intervals[-1]
            busy_intervals[-1] = (prev_s, max(prev_e, b_end))

    free_slots: List[Dict[str, Any]] = []
    cursor = window_start
    for b_s, b_e in busy_intervals:
        if b_s > cursor:
            dur = int((b_s - cursor).total_seconds() // 60)
            if dur >= 15:
                free_slots.append(
                    {
                        "start": cursor.isoformat(),
                        "end": b_s.isoformat(),
                        "duration_min": dur,
                    }
                )
        cursor = max(cursor, b_e)
    if window_end > cursor:
        dur = int((window_end - cursor).total_seconds() // 60)
        if dur >= 15:
            free_slots.append(
                {
                    "start": cursor.isoformat(),
                    "end": window_end.isoformat(),
                    "duration_min": dur,
                }
            )

    reschedule_suggestions: List[Dict[str, Any]] = []
    for conflict in conflicts:
        needed = min(120, max(30, conflict["movable_duration_min"]))
        candidate = next((slot for slot in free_slots if slot["duration_min"] >= needed), None)
        if candidate:
            cand_start = datetime.fromisoformat(candidate["start"])
            reschedule_suggestions.append(
                {
                    "event_to_move": conflict["movable_event"],
                    "conflicts_with": conflict["event_a"],
                    "suggested_start": cand_start.isoformat(),
                    "suggested_end": (cand_start + timedelta(minutes=needed)).isoformat(),
                    "reason": f"Resolves {conflict['overlap_minutes']}-minute overlap with '{conflict['event_a']}'.",
                }
            )

    total_busy_min = sum(ev["duration_min"] for ev in parsed_events)
    total_free_min = sum(s["duration_min"] for s in free_slots)

    return {
        "date": target_date.isoformat(),
        "timezone": tz.key,
        "upcoming_events": [
            {
                "id": ev["id"],
                "summary": ev["summary"],
                "start": ev["start"],
                "end": ev["end"],
                "duration_min": ev["duration_min"],
            }
            for ev in parsed_events
        ],
        "conflicts": conflicts,
        "free_slots": free_slots,
        "reschedule_suggestions": reschedule_suggestions,
        "total_busy_minutes": total_busy_min,
        "total_free_minutes": total_free_min,
        "overloaded": bool(total_busy_min >= 480 or len(conflicts) > 0),
    }


def get_user_calendar_context(
    user_id: str,
    db: Session,
    target_date_str: Optional[str] = None,
    timezone_name: str = "UTC",
    buffer_min: int = 15,
) -> Dict[str, Any]:
    """
    Safely gather calendar state for proactive intelligence.
    Works locally when Google Calendar is disconnected or Google credentials are absent.
    """
    oauth_token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )
    events: List[Dict[str, Any]] = []
    sync_error: Optional[str] = None

    if oauth_token:
        cached = get_cached_events(user_id)
        if cached is not None:
            events = cached
        elif oauth_token.auto_sync_enabled:
            try:
                res = sync_calendar_events(user_id, db, force_refresh=False)
                events = res.get("events", [])
            except Exception as exc:
                sync_error = str(exc)

    analysis = analyze_calendar_schedule(
        events=events,
        target_date_str=target_date_str,
        timezone_name=timezone_name,
        buffer_min=buffer_min,
    )
    analysis["calendar_connected"] = oauth_token is not None
    analysis["last_synced_at"] = (
        oauth_token.last_synced_at.isoformat()
        if oauth_token and oauth_token.last_synced_at
        else None
    )
    analysis["sync_warning"] = sync_error
    return analysis


def disconnect_calendar(user_id: str, db: Session) -> Dict[str, Any]:
    oauth_token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )
    if not oauth_token:
        invalidate_user_cache(user_id)
        return {"disconnected": True, "revoked_remotely": False}

    revoked_remotely = False
    token_to_revoke: Optional[str] = None
    try:
        if oauth_token.encrypted_refresh_token:
            token_to_revoke = decrypt_token(oauth_token.encrypted_refresh_token)
        elif oauth_token.encrypted_access_token:
            token_to_revoke = decrypt_token(oauth_token.encrypted_access_token)
    except Exception:
        token_to_revoke = None

    if token_to_revoke:
        try:
            resp = httpx.post(
                GOOGLE_REVOKE_URL,
                params={"token": token_to_revoke},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10.0,
            )
            revoked_remotely = resp.status_code == 200
        except Exception:
            revoked_remotely = False

    db.delete(oauth_token)
    db.commit()
    invalidate_user_cache(user_id)
    return {"disconnected": True, "revoked_remotely": revoked_remotely}
