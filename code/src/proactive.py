from datetime import date, datetime, timedelta, timezone
import hashlib
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

if __package__:
    from .calendar import (
        create_calendar_event,
        get_user_calendar_context,
        validate_timezone,
    )
    from .features import (
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
    )
    from .ml_pipeline import predict_with_active_model
    from .models import (
        DailyPlan,
        MemoryType,
        ProactiveRecommendation,
    )
    from .profiling import build_or_update_user_profile, get_user_profile
    from .retrieval import (
        create_user_memory,
        get_accessible_memories,
        retrieve_semantic_memories,
    )
else:
    from calendar import (
        create_calendar_event,
        get_user_calendar_context,
        validate_timezone,
    )
    from features import (
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
    )
    from ml_pipeline import predict_with_active_model
    from models import (
        DailyPlan,
        MemoryType,
        ProactiveRecommendation,
    )
    from profiling import build_or_update_user_profile, get_user_profile
    from retrieval import (
        create_user_memory,
        get_accessible_memories,
        retrieve_semantic_memories,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dedup_key(user_id: str, plan_date: str, rec_type: str, category: str) -> str:
    raw = f"{user_id}|{plan_date}|{rec_type}|{category}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _serialize_recommendation(rec: ProactiveRecommendation) -> Dict[str, Any]:
    return {
        "id": rec.id,
        "user_id": rec.user_id,
        "plan_date": rec.plan_date,
        "recommendation_type": rec.recommendation_type,
        "category": rec.category,
        "title": rec.title,
        "suggested_action": rec.suggested_action,
        "reason": rec.reason,
        "priority": rec.priority,
        "estimated_duration_min": rec.estimated_duration_min,
        "suggested_start": rec.suggested_start,
        "suggested_end": rec.suggested_end,
        "timezone": rec.timezone,
        "heuristic_score": rec.heuristic_score,
        "model_probability": rec.model_probability,
        "model_version": rec.model_version,
        "confidence_source": rec.confidence_source,
        "historical_evidence": rec.historical_evidence or [],
        "calendar_context": rec.calendar_context or {},
        "potential_conflicts": rec.potential_conflicts or [],
        "status": rec.status,
        "user_response_reason": rec.user_response_reason,
        "modified_start": rec.modified_start,
        "modified_duration_min": rec.modified_duration_min,
        "outcome_verified": rec.outcome_verified,
        "actual_completed": rec.actual_completed,
        "outcome_notes": rec.outcome_notes,
        "calendar_event_id": rec.calendar_event_id,
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
        "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
    }


def _evidence_items(
    query: str, db: Session, user_id: str, limit: int = 3
) -> List[Dict[str, Any]]:
    ret = retrieve_semantic_memories(
        query=query, db=db, user_id=user_id, limit=limit, persist_missing=True
    )
    items: List[Dict[str, Any]] = []
    for entry in ret.get("results", []):
        m = entry["memory"]
        items.append(
            {
                "content": m.content,
                "type": m.memory_type.value if hasattr(m.memory_type, "value") else str(m.memory_type),
                "is_inferred": bool(m.is_inferred),
                "evidence_status": "inferred_pattern" if m.is_inferred else "confirmed_record",
                "similarity_score": entry["similarity_score"],
            }
        )
    return items


def _allocate_slot(
    free_slots: List[Dict[str, Any]],
    desired_duration_min: int,
    buffer_min: int,
    prefer_window: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    """
    Allocate a non-overlapping block inside available `free_slots` and shrink/split
    the consumed slot in place so consecutive plan items never overlap.
    """
    candidates = list(range(len(free_slots)))
    if prefer_window == "afternoon":
        candidates.sort(
            key=lambda i: abs(datetime.fromisoformat(free_slots[i]["start"]).hour - 14)
        )
    elif prefer_window == "evening":
        candidates.sort(
            key=lambda i: abs(datetime.fromisoformat(free_slots[i]["start"]).hour - 18)
        )
    elif prefer_window == "morning":
        candidates.sort(
            key=lambda i: abs(datetime.fromisoformat(free_slots[i]["start"]).hour - 9)
        )

    for idx in candidates:
        slot = free_slots[idx]
        if slot["duration_min"] >= desired_duration_min:
            s_dt = datetime.fromisoformat(slot["start"])
            e_dt = s_dt + timedelta(minutes=desired_duration_min)
            slot_end = datetime.fromisoformat(slot["end"])

            next_start = e_dt + timedelta(minutes=max(0, buffer_min))
            if next_start < slot_end:
                slot["start"] = next_start.isoformat()
                slot["duration_min"] = int((slot_end - next_start).total_seconds() // 60)
            else:
                free_slots.pop(idx)

            return {"start": s_dt.isoformat(), "end": e_dt.isoformat()}
    return None


def _upsert_recommendation(
    db: Session,
    user_id: str,
    plan_date: str,
    payload: Dict[str, Any],
) -> ProactiveRecommendation:
    d_key = _dedup_key(
        user_id,
        plan_date,
        payload["recommendation_type"],
        payload["category"],
    )
    existing = (
        db.query(ProactiveRecommendation)
        .filter(
            ProactiveRecommendation.user_id == user_id,
            ProactiveRecommendation.dedup_key == d_key,
        )
        .first()
    )
    if existing is not None:
        # Preserve accepted/rejected/modified/verified user decisions
        if existing.status == "pending":
            for k, v in payload.items():
                setattr(existing, k, v)
            existing.updated_at = _utcnow()
            db.flush()
        return existing

    rec = ProactiveRecommendation(
        user_id=user_id,
        plan_date=plan_date,
        dedup_key=d_key,
        **payload,
    )
    db.add(rec)
    db.flush()
    return rec


def generate_proactive_recommendations_and_plan(
    user_id: str,
    db: Session,
    plan_date_str: Optional[str] = None,
    timezone_name: str = "UTC",
    travel_buffer_min: int = 15,
) -> Dict[str, Any]:
    tz = validate_timezone(timezone_name)
    target_date = (
        date.fromisoformat(plan_date_str)
        if plan_date_str
        else datetime.now(tz).date()
    )
    date_iso = target_date.isoformat()

    cal_ctx = get_user_calendar_context(
        user_id=user_id,
        db=db,
        target_date_str=date_iso,
        timezone_name=tz.key,
        buffer_min=travel_buffer_min,
    )
    profile = get_user_profile(user_id, db)
    prior_events = load_chronological_episodic_dataset(db)

    # Track prior recommendation rejections & uncompleted outcomes for this user
    past_recs = (
        db.query(ProactiveRecommendation)
        .filter(ProactiveRecommendation.user_id == user_id)
        .order_by(ProactiveRecommendation.created_at.desc())
        .limit(100)
        .all()
    )
    rejected_cats: Dict[str, int] = {}
    postponed_cats: Dict[str, int] = {}
    for pr in past_recs:
        if pr.status == "rejected":
            rejected_cats[pr.category] = rejected_cats.get(pr.category, 0) + 1
        if pr.outcome_verified and pr.actual_completed is False:
            postponed_cats[pr.category] = postponed_cats.get(pr.category, 0) + 1

    # Mutable copy of free slots for conflict-free plan allocation
    available_slots = [dict(s) for s in cal_ctx["free_slots"]]

    semantic_fixed = get_accessible_memories(
        db, user_id=user_id, memory_type=MemoryType.SEMANTIC
    )
    fixed_titles = [m.content for m in semantic_fixed[:5]]

    # Analyze category historical completion rates from dataset
    cat_stats: Dict[str, List[int]] = {}
    for ev in prior_events:
        cat_stats.setdefault(ev["category"], [0, 0])
        cat_stats[ev["category"]][ev["completed"]] += 1

    candidates: List[Dict[str, Any]] = []

    # 1. Schedule conflicts & rescheduling recommendations
    for idx, conflict in enumerate(cal_ctx["conflicts"]):
        resched = (
            cal_ctx["reschedule_suggestions"][idx]
            if idx < len(cal_ctx["reschedule_suggestions"])
            else None
        )
        cand_start = resched["suggested_start"] if resched else None
        cand_end = resched["suggested_end"] if resched else None
        candidates.append(
            {
                "recommendation_type": "conflict_resolution",
                "category": "Schedule",
                "title": f"Resolve Overlap: {conflict['event_a']} vs {conflict['event_b']}",
                "suggested_action": (
                    f"Reschedule '{conflict['movable_event']}' to {cand_start}"
                    if cand_start
                    else f"Review and resolve {conflict['overlap_minutes']}-minute overlap between '{conflict['event_a']}' and '{conflict['event_b']}'."
                ),
                "reason": f"Detected a {conflict['overlap_minutes']}-minute calendar conflict on {date_iso} ({tz.key}).",
                "priority": "high",
                "estimated_duration_min": max(30, min(120, conflict["movable_duration_min"])),
                "suggested_start": cand_start,
                "suggested_end": cand_end,
                "timezone": tz.key,
                "heuristic_score": 90.0,
                "model_probability": None,
                "model_version": None,
                "confidence_source": "heuristic_only",
                "historical_evidence": [],
                "calendar_context": {
                    "calendar_connected": cal_ctx["calendar_connected"],
                    "conflict": conflict,
                    "reschedule_suggestion": resched,
                },
                "potential_conflicts": [conflict],
            }
        )

    # 2. Overloaded schedule / recovery buffer recommendation
    if cal_ctx["overloaded"]:
        break_slot = _allocate_slot(available_slots, 30, buffer_min=10, prefer_window="afternoon")
        beh_ev = _evidence_items("high distraction completion drops", db, user_id, limit=2)
        candidates.append(
            {
                "recommendation_type": "overload_break_buffer",
                "category": "Break",
                "title": "Insert Recovery Break for Heavy Schedule",
                "suggested_action": "Protect a 30-minute recovery break and avoid adding extra unscheduled tasks today.",
                "reason": f"Schedule has {cal_ctx['total_busy_minutes']} busy minutes. Based on inferred behavioral patterns (not a guaranteed outcome), overload increases distraction.",
                "priority": "high",
                "estimated_duration_min": 30,
                "suggested_start": break_slot["start"] if break_slot else None,
                "suggested_end": break_slot["end"] if break_slot else None,
                "timezone": tz.key,
                "heuristic_score": 82.0,
                "model_probability": None,
                "model_version": None,
                "confidence_source": "heuristic_only",
                "historical_evidence": beh_ev,
                "calendar_context": {
                    "total_busy_minutes": cal_ctx["total_busy_minutes"],
                    "total_free_minutes": cal_ctx["total_free_minutes"],
                },
                "potential_conflicts": [],
            }
        )

    # 3. Suitable time blocks & risk detection for core activity categories
    activity_specs = [
        {
            "rec_type": "study_block",
            "category": "Academic",
            "title": "Protected Academic Study Block",
            "action": "Schedule a focused 60-minute study block for core coursework (OS / DBMS).",
            "query": "Academic study block OS DBMS completed afternoon evening",
            "duration": 60,
            "prefer_window": "afternoon",
        },
        {
            "rec_type": "skill_personal_block",
            "category": "Skill",
            "title": "Focused Skill / Project Practice",
            "action": "Dedicate a 45-minute uninterrupted window to skill development or project work.",
            "query": "Skill practice coding project completed session",
            "duration": 45,
            "prefer_window": "evening",
        },
        {
            "rec_type": "recovery_break",
            "category": "Break",
            "title": "Scheduled Recovery & Transition Break",
            "action": "Take a 30-minute break away from screens between intensive focus blocks.",
            "query": "Free break relaxation personal recovery time",
            "duration": 30,
            "prefer_window": "evening",
        },
    ]

    for spec in activity_specs:
        cat = spec["category"]
        if cat == "Break" and any(c["recommendation_type"] == "overload_break_buffer" for c in candidates):
            continue

        slot = _allocate_slot(
            available_slots,
            spec["duration"],
            buffer_min=travel_buffer_min,
            prefer_window=spec["prefer_window"],
        )
        evidence = _evidence_items(spec["query"], db, user_id, limit=3)
        top_sim = evidence[0]["similarity_score"] if evidence else 0.0

        slot_dt = (
            datetime.fromisoformat(slot["start"])
            if slot
            else datetime.combine(target_date, datetime.min.time()).replace(hour=15)
        )
        feats = extract_pre_prediction_features(
            scenario=spec["action"],
            target_dt=slot_dt,
            category=cat,
            duration_min=float(spec["duration"]),
            prior_events=prior_events,
            user_profile=profile,
            calendar_events=cal_ctx["upcoming_events"],
            semantic_similarity_top=top_sim,
        )
        ml_pred = predict_with_active_model(feats, db)

        # Calculate realistic priority & heuristic score reflecting historical miss risk + rejections
        incomp, comp = cat_stats.get(cat, [0, 0])
        cat_rate = (comp / (incomp + comp)) if (incomp + comp) > 0 else 0.5
        user_pref_w = float((profile.get("preferred_categories") or {}).get(cat, 0.0))
        rej_penalty = min(20.0, rejected_cats.get(cat, 0) * 6.0)
        postponed_cnt = postponed_cats.get(cat, 0)

        h_score = round(
            max(
                20.0,
                min(
                    94.0,
                    50.0 + top_sim * 25.0 + cat_rate * 15.0 + user_pref_w * 12.0 - rej_penalty,
                ),
            ),
            1,
        )

        # Detect potential miss risk (Academic historically 89 incomplete vs 84 completed, or user postponements)
        likely_miss = bool(
            postponed_cnt > 0
            or (cat == "Academic" and cat_rate < 0.52)
            or (ml_pred is not None and ml_pred["probability_pct"] < 45.0)
        )
        rec_type = "missed_activity_risk" if (likely_miss and postponed_cnt > 0) else spec["rec_type"]
        priority = "high" if (likely_miss or user_pref_w > 0.3) else "medium"

        miss_note = (
            f" Note: {cat} has a {round((1 - cat_rate) * 100)}% historical miss rate ({incomp} incomplete / {incomp + comp} total)"
            if (incomp + comp) > 0 and cat_rate < 0.6
            else ""
        )
        postpone_note = (
            f" Repeatedly postponed ({postponed_cnt} uncompleted outcomes recorded)."
            if postponed_cnt > 0
            else ""
        )
        slot_note = (
            f" Fits free slot {slot['start']} -> {slot['end']} with {travel_buffer_min}m buffer."
            if slot
            else " No open slot detected within daytime bounds; review schedule capacity."
        )

        candidates.append(
            {
                "recommendation_type": rec_type,
                "category": cat,
                "title": spec["title"],
                "suggested_action": spec["action"],
                "reason": f"Selected based on historical {cat} patterns and semantic evidence.{miss_note}{postpone_note}{slot_note}",
                "priority": priority,
                "estimated_duration_min": spec["duration"],
                "suggested_start": slot["start"] if slot else None,
                "suggested_end": slot["end"] if slot else None,
                "timezone": tz.key,
                "heuristic_score": h_score,
                "model_probability": ml_pred["probability_pct"] if ml_pred else None,
                "model_version": ml_pred["model_version"] if ml_pred else None,
                "confidence_source": "hybrid_ml_and_heuristic" if ml_pred else "heuristic_only",
                "historical_evidence": evidence,
                "calendar_context": {
                    "calendar_connected": cal_ctx["calendar_connected"],
                    "buffer_minutes": travel_buffer_min,
                    "fixed_commitments_count": len(fixed_titles),
                    "likely_to_miss": likely_miss,
                    "repeatedly_postponed_count": postponed_cnt,
                },
                "potential_conflicts": cal_ctx["conflicts"],
            }
        )

    persisted_recs = [
        _upsert_recommendation(db, user_id, date_iso, item) for item in candidates
    ]

    # Assemble non-overlapping chronological daily plan items
    plan_items: List[Dict[str, Any]] = []
    for ev in cal_ctx["upcoming_events"]:
        plan_items.append(
            {
                "item_type": "calendar_event",
                "title": ev["summary"],
                "start": ev["start"],
                "end": ev["end"],
                "duration_min": ev["duration_min"],
                "fixed": True,
                "source": "google_calendar",
            }
        )

    for rec in persisted_recs:
        if rec.status == "rejected":
            continue
        start_val = rec.modified_start or rec.suggested_start
        dur_val = rec.modified_duration_min or rec.estimated_duration_min
        end_val = rec.suggested_end
        if start_val and rec.modified_start:
            end_val = (
                datetime.fromisoformat(rec.modified_start) + timedelta(minutes=dur_val)
            ).isoformat()
        if start_val:
            plan_items.append(
                {
                    "item_type": "recommended_activity",
                    "recommendation_id": rec.id,
                    "title": rec.title,
                    "category": rec.category,
                    "start": start_val,
                    "end": end_val,
                    "duration_min": dur_val,
                    "priority": rec.priority,
                    "status": rec.status,
                    "reason": rec.reason,
                    "fixed": False,
                    "source": rec.confidence_source,
                }
            )

    plan_items.sort(key=lambda x: str(x.get("start") or ""))

    summary = {
        "calendar_connected": cal_ctx["calendar_connected"],
        "last_synced_at": cal_ctx["last_synced_at"],
        "upcoming_events_count": len(cal_ctx["upcoming_events"]),
        "conflicts_count": len(cal_ctx["conflicts"]),
        "free_slots_count": len(cal_ctx["free_slots"]),
        "total_free_minutes": cal_ctx["total_free_minutes"],
        "total_busy_minutes": cal_ctx["total_busy_minutes"],
        "overloaded": cal_ctx["overloaded"],
        "recommendations_count": len(persisted_recs),
        "travel_buffer_min": travel_buffer_min,
    }

    plan_row = (
        db.query(DailyPlan)
        .filter(DailyPlan.user_id == user_id, DailyPlan.plan_date == date_iso)
        .first()
    )
    if plan_row is None:
        plan_row = DailyPlan(
            user_id=user_id,
            plan_date=date_iso,
            timezone=tz.key,
            summary=summary,
            plan_items=plan_items,
            free_slots=cal_ctx["free_slots"],
            conflicts=cal_ctx["conflicts"],
        )
        db.add(plan_row)
    else:
        plan_row.timezone = tz.key
        plan_row.summary = summary
        plan_row.plan_items = plan_items
        plan_row.free_slots = cal_ctx["free_slots"]
        plan_row.conflicts = cal_ctx["conflicts"]
        plan_row.updated_at = _utcnow()

    db.commit()
    db.refresh(plan_row)

    return {
        "plan_id": plan_row.id,
        "plan_date": plan_row.plan_date,
        "timezone": plan_row.timezone,
        "summary": plan_row.summary,
        "plan_items": plan_row.plan_items,
        "free_slots": plan_row.free_slots,
        "conflicts": plan_row.conflicts,
        "reschedule_suggestions": cal_ctx["reschedule_suggestions"],
        "recommendations": [_serialize_recommendation(r) for r in persisted_recs],
    }


def respond_to_recommendation(
    user_id: str,
    rec_id: str,
    action: str,
    db: Session,
    reason: Optional[str] = None,
    modified_start: Optional[str] = None,
    modified_duration_min: Optional[int] = None,
) -> Dict[str, Any]:
    rec = (
        db.query(ProactiveRecommendation)
        .filter(
            ProactiveRecommendation.id == rec_id,
            ProactiveRecommendation.user_id == user_id,
        )
        .first()
    )
    if rec is None:
        raise LookupError("Recommendation not found for current user.")

    action_norm = action.strip().lower()
    if action_norm not in {"accept", "reject", "modify"}:
        raise ValueError("Action must be 'accept', 'reject', or 'modify'.")

    status_map = {"accept": "accepted", "reject": "rejected", "modify": "modified"}
    rec.status = status_map[action_norm]
    if reason:
        rec.user_response_reason = reason
    if action_norm == "modify":
        if modified_start:
            rec.modified_start = modified_start
        if modified_duration_min is not None:
            rec.modified_duration_min = int(modified_duration_min)
    # Acceptance NEVER implies outcome completion
    rec.outcome_verified = False
    rec.updated_at = _utcnow()
    db.commit()
    db.refresh(rec)
    return _serialize_recommendation(rec)


def record_recommendation_outcome(
    user_id: str,
    rec_id: str,
    completed: bool,
    db: Session,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    rec = (
        db.query(ProactiveRecommendation)
        .filter(
            ProactiveRecommendation.id == rec_id,
            ProactiveRecommendation.user_id == user_id,
        )
        .first()
    )
    if rec is None:
        raise LookupError("Recommendation not found for current user.")

    rec.outcome_verified = True
    rec.actual_completed = bool(completed)
    rec.outcome_notes = notes
    rec.updated_at = _utcnow()
    db.commit()
    db.refresh(rec)

    verb = "completed" if completed else "did not complete"
    create_user_memory(
        db=db,
        user_id=user_id,
        memory_type=MemoryType.EPISODIC,
        content=f"On {rec.plan_date}, I {verb} '{rec.title}' ({rec.category}).",
        metadata={
            "date": rec.plan_date,
            "category": rec.category,
            "recommendation_id": rec.id,
            "notes": notes,
        },
        is_inferred=False,
        confidence=1.0,
    )
    profile = build_or_update_user_profile(user_id, db)

    return {
        "recommendation": _serialize_recommendation(rec),
        "profile_updated": True,
        "verified_outcome_count": profile["verified_outcome_count"],
    }


def schedule_recommendation_to_calendar(
    user_id: str,
    rec_id: str,
    confirmed: bool,
    db: Session,
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    if not confirmed:
        raise ValueError(
            "Explicit user confirmation (confirmed=true) is required before creating a Google Calendar event."
        )

    rec = (
        db.query(ProactiveRecommendation)
        .filter(
            ProactiveRecommendation.id == rec_id,
            ProactiveRecommendation.user_id == user_id,
        )
        .first()
    )
    if rec is None:
        raise LookupError("Recommendation not found for current user.")

    start_str = rec.modified_start or rec.suggested_start
    dur_min = rec.modified_duration_min or rec.estimated_duration_min
    if not start_str:
        raise ValueError("Recommendation does not have a scheduled start time.")

    end_str = (
        datetime.fromisoformat(start_str) + timedelta(minutes=dur_min)
    ).isoformat()

    event = create_calendar_event(
        user_id=user_id,
        db=db,
        summary=rec.title,
        start_time=start_str,
        end_time=end_str,
        description=f"{rec.suggested_action}\n\nReason: {rec.reason}",
        timezone_name=rec.timezone or "UTC",
        allow_duplicate=allow_duplicate,
    )
    rec.calendar_event_id = event.get("id")
    if rec.status == "pending":
        rec.status = "accepted"
    rec.updated_at = _utcnow()
    db.commit()
    db.refresh(rec)

    return {
        "status": "scheduled",
        "event": event,
        "recommendation": _serialize_recommendation(rec),
    }
