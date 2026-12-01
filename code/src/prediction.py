from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

if __package__:
    from .cache import get_cached_events
    from .embeddings import cosine_similarity, encode_query, encode_texts
    from .features import (
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
    )
    from .ml_pipeline import predict_with_active_model
    from .models import Feedback, Memory, MemoryType, PredictionRecord, SimulationLog
    from .profiling import get_user_profile, infer_category_from_text
    from .retrieval import get_accessible_memories, retrieve_semantic_memories
else:
    from cache import get_cached_events
    from embeddings import cosine_similarity, encode_query, encode_texts
    from features import (
        extract_pre_prediction_features,
        load_chronological_episodic_dataset,
    )
    from ml_pipeline import predict_with_active_model
    from models import Feedback, Memory, MemoryType, PredictionRecord, SimulationLog
    from profiling import get_user_profile, infer_category_from_text
    from retrieval import get_accessible_memories, retrieve_semantic_memories

_DECISION_ARCHETYPES: List[Dict[str, str]] = [
    {
        "id": "evening_social_recovery",
        "description": "Attending an evening dinner invitation, social gathering, party, or late-night outing versus protecting rest and recovery routine.",
        "default_prediction": "You typically prefer to protect your evening recovery routine and decline unscheduled late social extensions unless priority commitments are clear.",
    },
    {
        "id": "focused_study_block",
        "description": "Studying academic subjects, preparing for exams, coding, deep work session, revising coursework like OS or DBMS.",
        "default_prediction": "Schedule a structured focus block; your historical patterns favor dedicated study windows with minimal distractions.",
    },
    {
        "id": "morning_routine_adherence",
        "description": "Waking up early, exercising, working out, breakfast, or maintaining morning habits and daily routines.",
        "default_prediction": "Maintain your established morning routine; adherence is strongest when early blocks remain uninterrupted.",
    },
    {
        "id": "workload_overcommitment",
        "description": "Accepting extra freelance work, overtime, a side project, or heavy additional responsibilities during busy weekday schedules.",
        "default_prediction": "Exercise caution before taking on extra workload; historical high-distraction or overloaded periods reduce task completion.",
    },
    {
        "id": "leisure_balance",
        "description": "Taking a break, gaming, watching a movie, or relaxing during free leisure hours.",
        "default_prediction": "Moderate leisure is sustainable inside planned break windows when kept balanced against pending commitments.",
    },
]

KNOWN_EPISODIC_CATEGORIES = {
    "Academic",
    "Skill",
    "Personal",
    "Leisure",
    "Content",
    "Routine",
    "Travel",
    "Break",
}

_COMPLETION_OBJECTIVE_KEYWORDS = (
    "complete", "finish", "skip", "attend", "study", "revise", "exam", "homework",
    "assignment", "lecture", "class", "workout", "gym", "exercise", "routine",
    "commute", "travel", "break", "lunch", "sleep", "practice", "coding", "project",
    "session", "task", "schedule", "plan", "tonight", "today", "tomorrow", "focus",
    "evening", "morning", "afternoon", "dinner", "party", "game", "gaming", "read",
)

_OPEN_DECISION_EXCLUSION_KEYWORDS = (
    "job offer", "salary", "relocate", "move to another city", "buy a ", "purchase a ",
    "which laptop", "which phone", "which car", "invest", "stocks", "crypto",
    "marry", "relationship advice", "resign", "quit my job", "career change",
)


def is_activity_completion_objective(
    scenario: str,
    category: str,
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    ctx = context or {}
    explicit_obj = str(ctx.get("prediction_objective") or ctx.get("objective") or "").strip().lower()
    if explicit_obj:
        if explicit_obj in {"activity_completion", "task_completion", "episodic_completion"}:
            return True, "Matched explicit activity_completion objective."
        return False, f"Requested objective '{explicit_obj}' does not match the episodic activity-completion model."

    lower = (scenario or "").lower()
    has_exclusion = any(kw in lower for kw in _OPEN_DECISION_EXCLUSION_KEYWORDS)
    has_completion_signal = any(kw in lower for kw in _COMPLETION_OBJECTIVE_KEYWORDS)

    if has_exclusion and not any(kw in lower for kw in ("complete", "finish", "schedule", "session", "task")):
        return False, "Prompt represents an open-ended decision rather than episodic activity completion."
    if category in KNOWN_EPISODIC_CATEGORIES or has_completion_signal:
        return True, "Scenario aligns with scheduled/episodic activity completion."
    return False, "Scenario lacks episodic activity-completion framing and maps to an unseen/general category."


def _retrieve_relevant_feedback(
    query_vec: List[float],
    db: Session,
    user_id: Optional[str],
    limit: int = 5,
) -> Dict[str, Any]:
    """Retrieve and rank feedback strictly scoped to the authenticated user."""
    if not user_id:
        return {
            "relevant_count": 0,
            "positive_count": 0,
            "negative_count": 0,
            "mean_alignment": 0.0,
            "items": [],
        }

    rows = (
        db.query(Feedback)
        .filter(Feedback.user_id == user_id)
        .order_by(Feedback.timestamp.desc())
        .limit(100)
        .all()
    )
    if not rows:
        return {
            "relevant_count": 0,
            "positive_count": 0,
            "negative_count": 0,
            "mean_alignment": 0.0,
            "items": [],
        }

    fb_vecs, _, _ = encode_texts([r.scenario for r in rows])
    scored = []
    for row, vec in zip(rows, fb_vecs):
        sim = cosine_similarity(query_vec, vec)
        if sim >= 0.25:
            scored.append((sim, row))

    scored.sort(key=lambda item: item[0], reverse=True)
    top_scored = scored[:limit]

    positive_count = sum(1 for _, r in top_scored if r.correct)
    negative_count = sum(1 for _, r in top_scored if not r.correct)
    total = len(top_scored)
    mean_alignment = (positive_count - negative_count) / total if total > 0 else 0.0

    items = [
        {
            "id": r.id,
            "scenario": r.scenario,
            "prediction": r.prediction,
            "chosen_action": r.chosen_action,
            "reason": r.reason,
            "outcome": r.outcome,
            "correct": r.correct,
            "weight": r.weight,
            "similarity": round(sim, 4),
        }
        for sim, r in top_scored
    ]

    return {
        "relevant_count": total,
        "positive_count": positive_count,
        "negative_count": negative_count,
        "mean_alignment": round(mean_alignment, 3),
        "items": items,
    }


def _get_recent_context(
    db: Session,
    user_id: Optional[str],
    request_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    recent_simulations: List[Dict[str, Any]] = []
    if user_id:
        logs = (
            db.query(SimulationLog)
            .filter(SimulationLog.user_id == user_id)
            .order_by(SimulationLog.created_at.desc())
            .limit(3)
            .all()
        )
        recent_simulations = [
            {
                "scenario": log.scenario,
                "prediction": log.prediction,
                "confidence": log.confidence,
            }
            for log in logs
        ]

    calendar_events: List[Dict[str, Any]] = []
    if user_id:
        cached_events = get_cached_events(user_id)
        if cached_events:
            calendar_events = cached_events[:5]

    recent_episodic = sorted(
        get_accessible_memories(db, user_id=user_id, memory_type=MemoryType.EPISODIC),
        key=lambda m: str(m.created_at or ""),
        reverse=True,
    )[:5]

    return {
        "recent_simulations": recent_simulations,
        "calendar_events": calendar_events,
        "recent_episodic_count": len(recent_episodic),
        "user_context": request_context or {},
    }


def _select_semantic_archetype(
    scenario_vec: List[float],
) -> tuple[Optional[Dict[str, str]], float]:
    arch_vecs, _, _ = encode_texts([a["description"] for a in _DECISION_ARCHETYPES])
    best_arch = None
    best_sim = -1.0
    for arch, vec in zip(_DECISION_ARCHETYPES, arch_vecs):
        sim = cosine_similarity(scenario_vec, vec)
        if sim > best_sim:
            best_sim = sim
            best_arch = arch
    return best_arch, best_sim


def _analyze_memory_evidence(retrieved_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    completed = 0
    not_completed = 0
    behavioral_notes: List[str] = []
    semantic_rules: List[str] = []

    for item in retrieved_results:
        m: Memory = item["memory"]
        text_lower = (m.content or "").lower()
        if m.memory_type == MemoryType.EPISODIC:
            if "did not complete" in text_lower:
                not_completed += 1
            elif "completed" in text_lower:
                completed += 1
        elif m.memory_type == MemoryType.BEHAVIORAL:
            behavioral_notes.append(m.content)
        elif m.memory_type == MemoryType.SEMANTIC:
            semantic_rules.append(m.content)

    total_outcomes = completed + not_completed
    completion_ratio = (completed / total_outcomes) if total_outcomes > 0 else None
    return {
        "completed": completed,
        "not_completed": not_completed,
        "completion_ratio": completion_ratio,
        "behavioral_notes": behavioral_notes,
        "semantic_rules": semantic_rules,
    }


def predict_decision(
    scenario: str,
    db: Session,
    user_id: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    limit: int = 5,
) -> Dict[str, Any]:
    scenario_text = (scenario or "").strip()
    if not scenario_text:
        return {
            "prediction": "Please provide a scenario description so Alter can evaluate relevant memories and context.",
            "confidence": 0.0,
            "heuristic_confidence": 0.0,
            "model_probability": None,
            "model_version": None,
            "confidence_source": "none",
            "prediction_id": None,
            "reasoning": [],
            "explanation": "No scenario text was supplied.",
            "contextual_factors": [],
            "confidence_breakdown": {
                "mean_top_similarity": 0.0,
                "evidence_agreement": 0.0,
                "feedback_alignment": 0.0,
                "heuristic_score": 0.0,
                "model_probability_pct": None,
                "calibration_note": "Heuristic evidence-weighted score derived from semantic similarity, memory agreement, and user feedback (not a trained ML probability).",
            },
            "feedback_summary": {
                "relevant_count": 0,
                "positive_count": 0,
                "negative_count": 0,
                "items": [],
            },
            "embedding_model": None,
            "fallback_used": False,
            "uncertainty": {
                "insufficient_evidence": True,
                "low_confidence": True,
                "abstained": True,
                "unseen_category": False,
                "inferred_category": None,
                "objective_matches_ml": False,
                "ml_applicability": "not_applicable_empty_input",
                "ml_withheld_reason": "No scenario text supplied.",
                "is_synthetic_model": False,
                "warnings": ["No scenario text was supplied."],
            },
        }

    context_str_parts: List[str] = []
    if context:
        for k, v in context.items():
            if v is not None and str(v).strip():
                context_str_parts.append(f"{k}: {v}")
    enriched_query = (
        f"{scenario_text} ({'; '.join(context_str_parts)})"
        if context_str_parts
        else scenario_text
    )

    scenario_vec, model_name, fallback_used = encode_query(enriched_query)
    retrieval = retrieve_semantic_memories(
        query=enriched_query,
        db=db,
        user_id=user_id,
        limit=limit,
        persist_missing=True,
    )
    retrieved_results = retrieval["results"]
    feedback_summary = _retrieve_relevant_feedback(scenario_vec, db, user_id=user_id)
    recent_ctx = _get_recent_context(db, user_id=user_id, request_context=context)
    evidence = _analyze_memory_evidence(retrieved_results)
    best_arch, arch_sim = _select_semantic_archetype(scenario_vec)

    user_profile = get_user_profile(user_id, db) if user_id else None
    explicit_category = str((context or {}).get("category") or "").strip()
    category = explicit_category or infer_category_from_text(scenario_text)
    unseen_category = category not in KNOWN_EPISODIC_CATEGORIES
    objective_matches, objective_reason = is_activity_completion_objective(
        scenario_text, category, context
    )
    prior_events = load_chronological_episodic_dataset(db)
    top_sim_val = retrieved_results[0]["similarity_score"] if retrieved_results else 0.0

    features_snapshot = extract_pre_prediction_features(
        scenario=scenario_text,
        target_dt=datetime.now(timezone.utc).replace(tzinfo=None),
        category=category,
        duration_min=float((context or {}).get("duration_min", 60.0)),
        prior_events=prior_events,
        user_profile=user_profile,
        calendar_events=recent_ctx["calendar_events"],
        semantic_similarity_top=top_sim_val,
        feedback_alignment=feedback_summary["mean_alignment"],
    )

    raw_ml_pred = predict_with_active_model(features_snapshot, db)
    ml_pred: Optional[Dict[str, Any]] = None
    ml_applicability = "no_active_model"
    ml_withheld_reason: Optional[str] = None

    if raw_ml_pred is not None:
        if not objective_matches and not raw_ml_pred.get("is_personalized"):
            ml_pred = None
            ml_applicability = "withheld_objective_mismatch"
            ml_withheld_reason = (
                f"Active model ({raw_ml_pred['model_version']}) is trained for synthetic activity completion "
                f"and was withheld because: {objective_reason}"
            )
        elif unseen_category:
            ml_pred = raw_ml_pred
            ml_applicability = "applied_with_unseen_category_warning"
        else:
            ml_pred = raw_ml_pred
            ml_applicability = "applied_activity_completion"

    contextual_factors: List[str] = []
    if retrieved_results:
        contextual_factors.append(
            f"Retrieved {len(retrieved_results)} semantic memory match(es) (top cosine similarity: {top_sim_val:.3f})"
        )
    if evidence["completed"] + evidence["not_completed"] > 0:
        contextual_factors.append(
            f"Episodic outcomes in similar context: {evidence['completed']} completed, {evidence['not_completed']} incomplete"
        )
    if evidence["semantic_rules"]:
        contextual_factors.append(
            f"Matched semantic commitment/preference: {evidence['semantic_rules'][0]}"
        )
    if evidence["behavioral_notes"]:
        contextual_factors.append(
            f"Matched behavioral pattern: {evidence['behavioral_notes'][0]}"
        )
    if user_profile and (user_profile["positive_feedback_count"] + user_profile["negative_feedback_count"]) > 0:
        cat_pref = (user_profile.get("preferred_categories") or {}).get(category)
        if cat_pref is not None:
            contextual_factors.append(
                f"User profile weight for {category}: {cat_pref:+.2f} (consistency {user_profile['behavioral_consistency']:.2f})"
            )
    if recent_ctx["calendar_events"]:
        contextual_factors.append(
            f"Calendar context: {len(recent_ctx['calendar_events'])} upcoming synchronized event(s) in cache"
        )
    if recent_ctx["recent_simulations"]:
        contextual_factors.append(
            f"Recent interaction context: {len(recent_ctx['recent_simulations'])} prior simulation(s)"
        )
    if context_str_parts:
        contextual_factors.append(f"Current situation context: {', '.join(context_str_parts)}")
    if ml_pred is not None:
        scope_tag = "synthetic activity-completion model" if not ml_pred.get("is_personalized") else "personalized model"
        contextual_factors.append(
            f"Supervised {scope_tag} ({ml_pred['model_version']}): {ml_pred['probability_pct']}% activity-completion likelihood"
        )
    elif ml_withheld_reason:
        contextual_factors.append(ml_withheld_reason)

    applied_feedback = None
    top_negative = next(
        (f for f in feedback_summary["items"] if not f["correct"] and f["similarity"] >= 0.45),
        None,
    )
    top_positive = next(
        (f for f in feedback_summary["items"] if f["correct"] and f["similarity"] >= 0.45),
        None,
    )

    if top_negative is not None:
        reason_note = f" ({top_negative['reason']})" if top_negative.get("reason") else ""
        prediction = (
            f"Adjusted from past feedback: in a similar situation you chose '{top_negative['chosen_action']}'{reason_note}; "
            f"Alter prioritizes that demonstrated preference here."
        )
        applied_feedback = top_negative
        predicted_label = 1
        contextual_factors.append(
            f"Negative feedback override applied from similar scenario (similarity {top_negative['similarity']:.3f})"
        )
    elif top_positive is not None:
        base_pred = (
            best_arch["default_prediction"]
            if best_arch is not None and arch_sim >= 0.25
            else "Prioritize existing schedule commitments before adding unscheduled tasks."
        )
        prediction = (
            f"{base_pred} Confirmed by matching past feedback where you chose '{top_positive['chosen_action']}'."
        )
        applied_feedback = top_positive
        predicted_label = 1
        contextual_factors.append(
            f"Reinforced by positive feedback (similarity {top_positive['similarity']:.3f})"
        )
    elif best_arch is not None and arch_sim >= 0.25:
        prediction = best_arch["default_prediction"]
        predicted_label = 0 if best_arch["id"] in {"evening_social_recovery", "workload_overcommitment"} else 1
    else:
        prediction = "Based on your retrieved historical routines, prioritize existing fixed commitments before adding new unscheduled tasks."
        predicted_label = 1 if (evidence["completion_ratio"] or 0.5) >= 0.5 else 0

    if evidence["completion_ratio"] is not None and evidence["completion_ratio"] < 0.4 and top_negative is None:
        prediction += " Note: similar past episodes had low completion, so keep scope realistic or schedule a protected buffer."
    if recent_ctx["calendar_events"]:
        next_ev = recent_ctx["calendar_events"][0]
        prediction += f" (Upcoming calendar item: '{next_ev.get('summary', 'Event')}'.)"

    # 1. Heuristic confidence score (explicitly separated from ML probability)
    sims = [max(0.0, r["similarity_score"]) for r in retrieved_results]
    mean_top_sim = (sum(sims) / len(sims)) if sims else 0.0
    comp_ratio = evidence["completion_ratio"]
    evidence_agreement = (
        abs(comp_ratio - 0.5) * 2.0 if comp_ratio is not None else 0.35
    )
    fb_align = feedback_summary["mean_alignment"]
    ctx_bonus = 0.05 if (recent_ctx["calendar_events"] or recent_ctx["recent_simulations"] or context_str_parts) else 0.0

    raw_score = (
        0.35
        + 0.40 * min(1.0, mean_top_sim)
        + 0.15 * evidence_agreement
        + 0.08 * fb_align
        + ctx_bonus
    )
    heuristic_confidence = round(max(15.0, min(95.0, raw_score * 100.0)), 1)

    no_episodic_outcomes = (evidence["completed"] + evidence["not_completed"] == 0)
    insufficient_evidence = bool(
        (len(retrieved_results) == 0)
        or (top_sim_val < 0.25 and feedback_summary["relevant_count"] == 0)
        or (not objective_matches and top_sim_val < 0.45 and no_episodic_outcomes and feedback_summary["relevant_count"] == 0)
    )
    if insufficient_evidence:
        heuristic_confidence = min(heuristic_confidence, 42.0)

    model_probability = ml_pred["probability_pct"] if ml_pred else None
    model_version = ml_pred["model_version"] if ml_pred else None
    confidence_source = "hybrid_ml_and_heuristic" if ml_pred else "heuristic_only"

    # Primary confidence displayed preserves heuristic fallback; when validated ML exists, report blended score transparently
    confidence = (
        round(0.7 * heuristic_confidence + 0.3 * model_probability, 1)
        if model_probability is not None
        else heuristic_confidence
    )

    abstained = bool(
        insufficient_evidence
        and applied_feedback is None
        and (
            top_sim_val < 0.30
            or not objective_matches
            or (not evidence["semantic_rules"] and not evidence["behavioral_notes"])
        )
    )
    if abstained:
        reason_detail = (
            objective_reason
            if not objective_matches
            else "no strongly matching memories or verified behavioral outcomes support a reliable recommendation"
        )
        prediction = (
            f"Abstained due to insufficient personal evidence ({reason_detail}). "
            "Please add relevant context or log verified outcomes before relying on automated predictions here."
        )
        confidence = min(35.0, heuristic_confidence)
        confidence_source = "abstained_insufficient_evidence"

    low_confidence = bool(
        abstained
        or insufficient_evidence
        or unseen_category
        or confidence < 52.0
        or (model_probability is not None and 42.0 <= model_probability <= 58.0)
    )

    uncertainty_warnings: List[str] = []
    if ml_withheld_reason:
        uncertainty_warnings.append(ml_withheld_reason)
    if unseen_category:
        uncertainty_warnings.append(
            f"Category '{category}' is unseen in episodic training data; completion priors may not generalize."
        )
    if insufficient_evidence:
        uncertainty_warnings.append(
            "Insufficient semantic or historical evidence matched this prompt."
        )
    if ml_pred is not None and not ml_pred.get("is_personalized"):
        uncertainty_warnings.append(
            "ML completion probability comes from synthetic episodic data rather than verified personal outcomes."
        )
    if model_probability is not None and 42.0 <= model_probability <= 58.0:
        uncertainty_warnings.append(
            "ML completion probability sits near the 50% decision boundary (ambiguous likelihood)."
        )

    explanation_parts = [
        f"Evaluated '{scenario_text}' using {retrieval['model_name']} embeddings ({'offline fallback active' if retrieval['fallback_used'] else 'semantic model'})."
    ]
    if retrieved_results:
        explanation_parts.append(
            f"Top supporting memory matched with cosine similarity {top_sim_val:.3f}."
        )
    if applied_feedback:
        explanation_parts.append(
            f"Incorporated user feedback from a similar past scenario (chosen action: {applied_feedback['chosen_action']})."
        )
    if ml_pred is not None:
        explanation_parts.append(
            f"Active ML model {model_version} estimated {model_probability}% ({'calibrated' if ml_pred['calibrated'] else 'uncalibrated'}) activity-completion likelihood vs heuristic score {heuristic_confidence}%."
        )
    elif ml_withheld_reason:
        explanation_parts.append(ml_withheld_reason)
    if abstained:
        explanation_parts.append("Recommendation abstained due to insufficient supporting evidence.")

    pred_record = PredictionRecord(
        user_id=user_id,
        scenario=scenario_text,
        predicted_action=prediction,
        predicted_label=predicted_label,
        heuristic_confidence=heuristic_confidence,
        model_probability=model_probability,
        model_version=model_version,
        features_snapshot=features_snapshot,
    )
    sim_log = SimulationLog(
        user_id=user_id,
        scenario=scenario_text,
        prediction=prediction,
        confidence=confidence,
    )
    prediction_id: Optional[str] = None
    simulation_id: Optional[str] = None
    try:
        db.add(pred_record)
        db.add(sim_log)
        db.commit()
        db.refresh(pred_record)
        db.refresh(sim_log)
        prediction_id = pred_record.id
        simulation_id = sim_log.id
    except Exception:
        db.rollback()

    return {
        "prediction": prediction,
        "confidence": confidence,
        "heuristic_confidence": heuristic_confidence,
        "model_probability": model_probability,
        "model_version": model_version,
        "confidence_source": confidence_source,
        "prediction_id": prediction_id,
        "simulation_id": simulation_id,
        "explanation": " ".join(explanation_parts),
        "contextual_factors": contextual_factors,
        "confidence_breakdown": {
            "mean_top_similarity": round(mean_top_sim, 4),
            "top_semantic_similarity": round(top_sim_val, 4),
            "evidence_agreement": round(evidence_agreement, 4),
            "feedback_alignment": fb_align,
            "context_bonus": ctx_bonus,
            "heuristic_score": heuristic_confidence,
            "model_probability_pct": model_probability,
            "model_calibrated": bool(ml_pred["calibrated"]) if ml_pred else False,
            "ml_applicability": ml_applicability,
            "calibration_note": (
                "Hybrid score keeping semantic similarity, heuristic evidence confidence, and calibrated/raw ML completion probability separated."
                if ml_pred
                else "Heuristic evidence-weighted score derived from semantic similarity, memory agreement, and user feedback (ML completion probability withheld or unavailable)."
            ),
        },
        "uncertainty": {
            "insufficient_evidence": insufficient_evidence,
            "low_confidence": low_confidence,
            "abstained": abstained,
            "unseen_category": unseen_category,
            "inferred_category": category,
            "objective_matches_ml": objective_matches,
            "ml_applicability": ml_applicability,
            "ml_withheld_reason": ml_withheld_reason,
            "is_synthetic_model": bool(ml_pred and not ml_pred.get("is_personalized")),
            "warnings": uncertainty_warnings,
        },
        "feedback_summary": feedback_summary,
        "reasoning": [
            {
                "id": item["memory"].id,
                "content": item["memory"].content,
                "type": (
                    item["memory"].memory_type.value
                    if hasattr(item["memory"].memory_type, "value")
                    else str(item["memory"].memory_type)
                ),
                "is_inferred": item["memory"].is_inferred,
                "similarity": item["similarity_score"],
            }
            for item in retrieved_results
        ],
        "embedding_model": retrieval["model_name"],
        "fallback_used": retrieval["fallback_used"],
    }
