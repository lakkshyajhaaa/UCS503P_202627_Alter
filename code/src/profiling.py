from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

if __package__:
    from .cache import get_cached_events
    from .embeddings import cosine_similarity, encode_texts
    from .models import (
        Feedback,
        Memory,
        MemoryOwnership,
        MemoryType,
        OAuthToken,
        PredictionRecord,
        UserPreference,
        UserProfile,
    )
else:
    from cache import get_cached_events
    from embeddings import cosine_similarity, encode_texts
    from models import (
        Feedback,
        Memory,
        MemoryOwnership,
        MemoryType,
        OAuthToken,
        PredictionRecord,
        UserPreference,
        UserProfile,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def compute_time_window(hour: Optional[int]) -> str:
    if hour is None:
        return "unspecified"
    if 5 <= hour <= 11:
        return "morning"
    if 12 <= hour <= 16:
        return "afternoon"
    if 17 <= hour <= 21:
        return "evening"
    return "night"


def compute_recency_weight(
    ts: Optional[datetime],
    now: Optional[datetime] = None,
    half_life_days: float = 30.0,
) -> float:
    if ts is None:
        return 1.0
    ref = now or _utcnow()
    naive_ts = ts.replace(tzinfo=None) if ts.tzinfo else ts
    age_days = max(0.0, (ref - naive_ts).total_seconds() / 86400.0)
    weight = 0.5 ** (age_days / max(1.0, half_life_days))
    return round(max(0.1, min(1.0, weight)), 4)


def infer_category_from_text(text: str) -> str:
    lower = (text or "").lower()
    if any(k in lower for k in ["study", "exam", "os", "dbms", "academic", "class", "lecture", "homework", "revision"]):
        return "Academic"
    if any(k in lower for k in ["skill", "coding", "practice", "project", "freelance", "workshop"]):
        return "Skill"
    if any(k in lower for k in ["dinner", "party", "social", "friends", "banquet", "invitation", "personal", "family"]):
        return "Personal"
    if any(k in lower for k in ["game", "gaming", "movie", "leisure", "netflix", "relax"]):
        return "Leisure"
    if any(k in lower for k in ["content", "video", "youtube", "read", "article", "podcast"]):
        return "Content"
    if any(k in lower for k in ["morning", "breakfast", "wake", "routine", "workout", "exercise", "gym", "sleep"]):
        return "Routine"
    if any(k in lower for k in ["travel", "commute", "trip", "flight"]):
        return "Travel"
    if any(k in lower for k in ["break", "lunch", "rest"]):
        return "Break"
    return "General"


def infer_time_window_from_text(text: str) -> Optional[str]:
    lower = (text or "").lower()
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", lower)
    if m:
        hour = int(m.group(1)) % 24
        return compute_time_window(hour)
    if any(k in lower for k in ["morning", "breakfast", "early", "am"]):
        return "morning"
    if any(k in lower for k in ["afternoon", "lunch", "noon"]):
        return "afternoon"
    if any(k in lower for k in ["evening", "dinner", "sunset"]):
        return "evening"
    if any(k in lower for k in ["night", "tonight", "late", "midnight"]):
        return "night"
    return None


def _upsert_preference(
    db: Session,
    pref_cache: Dict[str, UserPreference],
    user_id: str,
    key: str,
    signal: float,
    value_label: str,
    contradiction: bool = False,
) -> UserPreference:
    pref = pref_cache.get(key)
    if pref is None:
        pref = UserPreference(
            user_id=user_id,
            preference_key=key,
            preference_value=value_label,
            weight=round(max(-1.0, min(1.0, signal)), 4),
            evidence_count=1,
            contradiction_count=1 if contradiction else 0,
        )
        db.add(pref)
        pref_cache[key] = pref
    else:
        total = pref.evidence_count + 1
        blended = ((pref.weight * pref.evidence_count) + signal) / total
        pref.weight = round(max(-1.0, min(1.0, blended)), 4)
        pref.preference_value = value_label
        pref.evidence_count = total
        if contradiction:
            pref.contradiction_count += 1
        pref.last_updated_at = _utcnow()
    return pref


def build_or_update_user_profile(user_id: str, db: Session) -> Dict[str, Any]:
    """
    Recompute a user's behavioral profile strictly from their own verified feedback,
    verified actual prediction outcomes, owned private memories, and connected calendar.
    Never treats unverified AI predictions as confirmed user behavior.
    """
    now = _utcnow()

    feedback_rows = (
        db.query(Feedback)
        .filter(Feedback.user_id == user_id)
        .order_by(Feedback.timestamp.asc())
        .all()
    )
    verified_preds = (
        db.query(PredictionRecord)
        .filter(
            PredictionRecord.user_id == user_id,
            PredictionRecord.outcome_verified == True,
        )
        .order_by(PredictionRecord.outcome_recorded_at.asc())
        .all()
    )
    private_memories = (
        db.query(Memory)
        .join(MemoryOwnership, Memory.id == MemoryOwnership.memory_id)
        .filter(MemoryOwnership.user_id == user_id)
        .all()
    )
    oauth_token = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.provider == "google")
        .first()
    )
    cached_calendar = get_cached_events(user_id) or []

    # Reset user preferences for clean, reproducible recomputation
    db.query(UserPreference).filter(UserPreference.user_id == user_id).delete()
    db.flush()
    pref_cache: Dict[str, UserPreference] = {}

    category_stats: Dict[str, Dict[str, float]] = {}
    time_stats: Dict[str, Dict[str, float]] = {}

    pos_feedback = 0
    neg_feedback = 0
    contradiction_events = 0
    positive_outcomes = 0
    total_verified_outcomes = 0

    # Track semantic feedback history to detect contradictory signals
    seen_fb_texts: List[str] = []
    seen_fb_vecs: List[List[float]] = []
    seen_fb_labels: List[bool] = []

    if feedback_rows:
        fb_vecs, _, _ = encode_texts([r.scenario for r in feedback_rows])
    else:
        fb_vecs = []

    for row, vec in zip(feedback_rows, fb_vecs):
        w = compute_recency_weight(row.timestamp, now=now)
        row.weight = w
        is_pos = bool(row.correct)
        if is_pos:
            pos_feedback += 1
        else:
            neg_feedback += 1

        # Detect contradiction against earlier feedback
        contradicted = False
        for prev_vec, prev_label in zip(seen_fb_vecs, seen_fb_labels):
            if cosine_similarity(vec, prev_vec) >= 0.70 and prev_label != is_pos:
                contradicted = True
                contradiction_events += 1
                break

        seen_fb_texts.append(row.scenario)
        seen_fb_vecs.append(vec)
        seen_fb_labels.append(is_pos)

        signal = (1.0 if is_pos else -0.8) * w
        if contradicted:
            signal *= 0.6  # dampen contradictory signal weight

        cat = infer_category_from_text(f"{row.scenario} {row.chosen_action}")
        bucket = category_stats.setdefault(cat, {"weighted_sum": 0.0, "weight_total": 0.0})
        bucket["weighted_sum"] += signal
        bucket["weight_total"] += w

        tw = infer_time_window_from_text(row.scenario)
        if tw:
            t_bucket = time_stats.setdefault(tw, {"weighted_sum": 0.0, "weight_total": 0.0})
            t_bucket["weighted_sum"] += signal
            t_bucket["weight_total"] += w
            _upsert_preference(
                db,
                pref_cache,
                user_id,
                f"time_window:{tw}",
                signal,
                "prefer" if signal >= 0 else "caution",
                contradiction=contradicted,
            )

        _upsert_preference(
            db,
            pref_cache,
            user_id,
            f"category:{cat}",
            signal,
            row.chosen_action,
            contradiction=contradicted,
        )

    for pred in verified_preds:
        total_verified_outcomes += 1
        w = compute_recency_weight(pred.outcome_recorded_at or pred.created_at, now=now)
        if pred.actual_label == 1:
            positive_outcomes += 1
            sig = 1.0 * w
        elif pred.actual_label == 0:
            sig = -1.0 * w
        else:
            sig = 0.0

        cat = infer_category_from_text(f"{pred.scenario} {pred.actual_outcome or ''}")
        if pred.actual_label is not None:
            bucket = category_stats.setdefault(cat, {"weighted_sum": 0.0, "weight_total": 0.0})
            bucket["weighted_sum"] += sig
            bucket["weight_total"] += w
            _upsert_preference(
                db,
                pref_cache,
                user_id,
                f"category:{cat}",
                sig,
                pred.actual_outcome or ("completed" if pred.actual_label == 1 else "declined"),
            )

    for mem in private_memories:
        meta = mem.metadata_ or {}
        cat = meta.get("category") or infer_category_from_text(mem.content)
        text_lower = (mem.content or "").lower()
        if mem.memory_type == MemoryType.EPISODIC:
            total_verified_outcomes += 1
            if "did not complete" in text_lower:
                sig = -0.8
            elif "completed" in text_lower:
                positive_outcomes += 1
                sig = 0.8
            else:
                sig = 0.0
            if sig != 0.0:
                bucket = category_stats.setdefault(cat, {"weighted_sum": 0.0, "weight_total": 0.0})
                bucket["weighted_sum"] += sig
                bucket["weight_total"] += 1.0
                _upsert_preference(db, pref_cache, user_id, f"category:{cat}", sig, "completed" if sig > 0 else "incomplete")

    preferred_categories = {
        cat: round(vals["weighted_sum"] / max(1e-6, vals["weight_total"]), 4)
        for cat, vals in category_stats.items()
    }
    time_of_day_preferences = {
        tw: round(vals["weighted_sum"] / max(1e-6, vals["weight_total"]), 4)
        for tw, vals in time_stats.items()
    }

    total_fb = pos_feedback + neg_feedback
    avg_completion_rate = (
        round(positive_outcomes / total_verified_outcomes, 4)
        if total_verified_outcomes > 0
        else 0.0
    )
    if total_fb + total_verified_outcomes > 0:
        conflict_penalty = contradiction_events / max(1, total_fb)
        behavioral_consistency = round(max(0.0, min(1.0, 1.0 - conflict_penalty * 0.5)), 4)
    else:
        behavioral_consistency = 0.0

    # Also summarize shared baseline schedule insights separately (labeled clearly as baseline)
    baseline_episodic = db.query(Memory).filter(Memory.memory_type == MemoryType.EPISODIC).all()
    base_comp = sum(1 for m in baseline_episodic if "completed" in m.content and "did not complete" not in m.content)
    base_total = len(baseline_episodic)

    profile_summary = {
        "calendar_connected": oauth_token is not None,
        "cached_calendar_events": len(cached_calendar),
        "contradiction_events": contradiction_events,
        "private_memories_count": len(private_memories),
        "baseline_reference": {
            "episodic_records": base_total,
            "baseline_completion_rate": round(base_comp / base_total, 4) if base_total else 0.0,
        },
    }

    profile = db.query(UserProfile).filter(UserProfile.user_id == user_id).first()
    if profile is None:
        profile = UserProfile(
            user_id=user_id,
            preferred_categories=preferred_categories,
            time_of_day_preferences=time_of_day_preferences,
            avg_completion_rate=avg_completion_rate,
            behavioral_consistency=behavioral_consistency,
            positive_feedback_count=pos_feedback,
            negative_feedback_count=neg_feedback,
            verified_outcome_count=total_verified_outcomes,
            profile_summary=profile_summary,
        )
        db.add(profile)
    else:
        profile.preferred_categories = preferred_categories
        profile.time_of_day_preferences = time_of_day_preferences
        profile.avg_completion_rate = avg_completion_rate
        profile.behavioral_consistency = behavioral_consistency
        profile.positive_feedback_count = pos_feedback
        profile.negative_feedback_count = neg_feedback
        profile.verified_outcome_count = total_verified_outcomes
        profile.profile_summary = profile_summary
        profile.updated_at = now

    db.commit()
    db.refresh(profile)

    prefs = (
        db.query(UserPreference)
        .filter(UserPreference.user_id == user_id)
        .order_by(UserPreference.weight.desc())
        .all()
    )

    return {
        "user_id": profile.user_id,
        "preferred_categories": profile.preferred_categories,
        "time_of_day_preferences": profile.time_of_day_preferences,
        "avg_completion_rate": profile.avg_completion_rate,
        "behavioral_consistency": profile.behavioral_consistency,
        "positive_feedback_count": profile.positive_feedback_count,
        "negative_feedback_count": profile.negative_feedback_count,
        "verified_outcome_count": profile.verified_outcome_count,
        "profile_summary": profile.profile_summary,
        "learned_preferences": [
            {
                "key": p.preference_key,
                "value": p.preference_value,
                "weight": p.weight,
                "evidence_count": p.evidence_count,
                "contradiction_count": p.contradiction_count,
                "last_updated_at": p.last_updated_at.isoformat() if p.last_updated_at else None,
            }
            for p in prefs
        ],
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
    }


def get_user_profile(user_id: str, db: Session) -> Dict[str, Any]:
    return build_or_update_user_profile(user_id, db)
