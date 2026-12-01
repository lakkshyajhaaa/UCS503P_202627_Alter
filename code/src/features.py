from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

if __package__:
    from .models import Feedback, Memory, MemoryType
    from .profiling import compute_recency_weight, infer_category_from_text
else:
    from models import Feedback, Memory, MemoryType
    from profiling import compute_recency_weight, infer_category_from_text

FEATURE_NAMES: List[str] = [
    "hour_of_day",
    "hour_sin",
    "hour_cos",
    "day_of_week_num",
    "is_weekend",
    "duration_min",
    "is_fixed_commitment",
    "historical_completion_rate",
    "category_completion_rate",
    "recent_7d_completion_rate",
    "prior_streak",
    "calendar_conflict_count",
    "semantic_similarity_top",
    "user_preference_weight",
    "relevant_feedback_alignment",
    "behavioral_consistency",
    "cat_academic",
    "cat_personal_skill",
    "cat_leisure_content",
    "cat_routine_travel_break",
]

_FIXED_CATEGORIES = {"Routine", "Travel", "Break", "Fixed Commitment"}


def parse_episodic_memory_event(mem: Memory) -> Optional[Dict[str, Any]]:
    """
    Parse chronological schedule event details from an EPISODIC memory record.
    Used for historical timeline ordering and leakage-free feature engineering.
    """
    if mem.memory_type != MemoryType.EPISODIC:
        return None
    content = mem.content or ""
    meta = mem.metadata_ or {}

    date_str = meta.get("date")
    if not date_str:
        dm = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", content)
        if dm:
            date_str = dm.group(1)

    tm = re.search(r"from (\d{2}):(\d{2}) to (\d{2}):(\d{2})", content)
    start_hour = int(tm.group(1)) if tm else 12
    start_min = int(tm.group(2)) if tm else 0
    end_hour = int(tm.group(3)) if tm else start_hour + 1
    end_min = int(tm.group(4)) if tm else start_min

    if date_str:
        try:
            base_dt = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            base_dt = mem.created_at or datetime(2026, 9, 1)
    else:
        base_dt = mem.created_at or datetime(2026, 9, 1)

    event_dt = base_dt.replace(hour=start_hour % 24, minute=start_min % 60, second=0, microsecond=0)

    duration = meta.get("duration")
    if duration is None or (isinstance(duration, float) and not math.isfinite(duration)):
        diff_mins = (end_hour * 60 + end_min) - (start_hour * 60 + start_min)
        duration = float(diff_mins if diff_mins > 0 else 60)
    else:
        duration = float(duration)

    category = meta.get("category") or infer_category_from_text(content)
    completed = 0 if "did not complete" in content.lower() else 1

    return {
        "memory_id": mem.id,
        "timestamp": event_dt,
        "hour_of_day": start_hour % 24,
        "day_of_week_num": event_dt.weekday(),
        "duration_min": duration,
        "category": category,
        "completed": completed,
        "content": content,
    }


def _count_calendar_conflicts(
    calendar_events: Optional[List[Dict[str, Any]]],
    target_dt: datetime,
    duration_min: float,
) -> int:
    if not calendar_events:
        return 0
    window_start = target_dt
    window_end = target_dt + timedelta(minutes=max(15.0, duration_min))
    conflicts = 0
    for ev in calendar_events:
        s_raw = ev.get("start")
        e_raw = ev.get("end")
        if not s_raw:
            continue
        try:
            s_dt = datetime.fromisoformat(str(s_raw).replace("Z", "+00:00")).replace(tzinfo=None)
            e_dt = (
                datetime.fromisoformat(str(e_raw).replace("Z", "+00:00")).replace(tzinfo=None)
                if e_raw
                else s_dt + timedelta(hours=1)
            )
            if s_dt < window_end and e_dt > window_start:
                conflicts += 1
        except Exception:
            continue
    return conflicts


def extract_pre_prediction_features(
    scenario: str,
    target_dt: Optional[datetime] = None,
    category: Optional[str] = None,
    duration_min: float = 60.0,
    prior_events: Optional[List[Dict[str, Any]]] = None,
    prior_feedback: Optional[List[Feedback]] = None,
    user_profile: Optional[Dict[str, Any]] = None,
    calendar_events: Optional[List[Dict[str, Any]]] = None,
    semantic_similarity_top: float = 0.0,
    feedback_alignment: Optional[float] = None,
) -> Dict[str, float]:
    """
    Extract strictly pre-prediction features available BEFORE `target_dt`.
    Filters out any episodic record or feedback whose timestamp is >= `target_dt`
    to guarantee zero temporal data leakage.
    """
    ref_dt = (
        target_dt.replace(tzinfo=None)
        if target_dt is not None and target_dt.tzinfo
        else (target_dt or datetime.now(timezone.utc).replace(tzinfo=None))
    )

    resolved_cat = category or infer_category_from_text(scenario)
    hour = float(ref_dt.hour)
    dow = float(ref_dt.weekday())
    is_weekend = 1.0 if ref_dt.weekday() >= 5 else 0.0
    is_fixed = 1.0 if resolved_cat in _FIXED_CATEGORIES else 0.0

    # Strictly filter prior historical events before ref_dt
    strict_prior = [
        ev for ev in (prior_events or []) if ev.get("timestamp") and ev["timestamp"] < ref_dt
    ]
    strict_prior.sort(key=lambda e: e["timestamp"])

    if strict_prior:
        hist_rate = sum(e["completed"] for e in strict_prior) / len(strict_prior)
        cat_events = [e for e in strict_prior if e["category"] == resolved_cat]
        cat_rate = (
            sum(e["completed"] for e in cat_events) / len(cat_events)
            if cat_events
            else hist_rate
        )
        cutoff_7d = ref_dt - timedelta(days=7)
        recent_7d = [e for e in strict_prior if e["timestamp"] >= cutoff_7d]
        recent_7d_rate = (
            sum(e["completed"] for e in recent_7d) / len(recent_7d)
            if recent_7d
            else hist_rate
        )

        # Signed streak prior to ref_dt (positive consecutive completions, negative consecutive misses)
        last_val = strict_prior[-1]["completed"]
        streak = 0
        for e in reversed(strict_prior):
            if e["completed"] == last_val:
                streak += 1
            else:
                break
        prior_streak = float(streak if last_val == 1 else -streak)
    else:
        hist_rate = 0.5
        cat_rate = 0.5
        recent_7d_rate = 0.5
        prior_streak = 0.0

    # Strictly filter prior feedback before ref_dt
    if feedback_alignment is not None:
        fb_align = float(feedback_alignment)
    else:
        strict_fb = [
            fb
            for fb in (prior_feedback or [])
            if fb.timestamp and fb.timestamp.replace(tzinfo=None) < ref_dt
        ]
        if strict_fb:
            w_sum = 0.0
            s_sum = 0.0
            for fb in strict_fb:
                w = compute_recency_weight(fb.timestamp, now=ref_dt)
                w_sum += w
                s_sum += (1.0 if fb.correct else -1.0) * w
            fb_align = s_sum / max(1e-6, w_sum)
        else:
            fb_align = 0.0

    pref_weight = 0.0
    consistency = 0.0
    if user_profile:
        pref_weight = float(
            (user_profile.get("preferred_categories") or {}).get(resolved_cat, 0.0)
        )
        consistency = float(user_profile.get("behavioral_consistency", 0.0))

    conflicts = float(_count_calendar_conflicts(calendar_events, ref_dt, duration_min))

    return {
        "hour_of_day": hour,
        "hour_sin": round(math.sin(2.0 * math.pi * hour / 24.0), 6),
        "hour_cos": round(math.cos(2.0 * math.pi * hour / 24.0), 6),
        "day_of_week_num": dow,
        "is_weekend": is_weekend,
        "duration_min": float(duration_min),
        "is_fixed_commitment": is_fixed,
        "historical_completion_rate": round(hist_rate, 6),
        "category_completion_rate": round(cat_rate, 6),
        "recent_7d_completion_rate": round(recent_7d_rate, 6),
        "prior_streak": prior_streak,
        "calendar_conflict_count": conflicts,
        "semantic_similarity_top": round(float(semantic_similarity_top), 6),
        "user_preference_weight": round(pref_weight, 6),
        "relevant_feedback_alignment": round(fb_align, 6),
        "behavioral_consistency": round(consistency, 6),
        "cat_academic": 1.0 if resolved_cat == "Academic" else 0.0,
        "cat_personal_skill": 1.0 if resolved_cat in {"Personal", "Skill"} else 0.0,
        "cat_leisure_content": 1.0 if resolved_cat in {"Leisure", "Content"} else 0.0,
        "cat_routine_travel_break": 1.0 if resolved_cat in _FIXED_CATEGORIES else 0.0,
    }


def vectorize_features(feature_dict: Dict[str, float]) -> List[float]:
    return [float(feature_dict.get(name, 0.0)) for name in FEATURE_NAMES]


def load_chronological_episodic_dataset(db: Session) -> List[Dict[str, Any]]:
    memories = (
        db.query(Memory)
        .filter(Memory.memory_type == MemoryType.EPISODIC)
        .all()
    )
    parsed = []
    for m in memories:
        ev = parse_episodic_memory_event(m)
        if ev is not None:
            parsed.append(ev)
    parsed.sort(key=lambda e: e["timestamp"])
    return parsed
