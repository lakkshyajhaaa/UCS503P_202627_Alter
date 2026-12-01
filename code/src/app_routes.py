from collections import Counter
from datetime import datetime, timezone
import hashlib
import math
from typing import Any, Dict, List, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

if __package__:
    from .auth_routes import get_current_user, get_optional_current_user
    from .config import EMBEDDING_MODEL_NAME
    from .database import get_db
    from .embeddings import encode_query
    from .features import load_chronological_episodic_dataset
    from .models import (
        DailyPlan,
        Feedback,
        Memory,
        MemoryEmbedding,
        MemoryOwnership,
        MemoryType,
        OAuthToken,
        PredictionRecord,
        ProactiveRecommendation,
        ProactiveReminder,
        SimulationLog,
        User,
        UserGoal,
        UserPreference,
        UserProfile,
    )
    from .profiling import compute_time_window, get_user_profile, infer_category_from_text
    from .retrieval import get_accessible_memories
else:
    from auth_routes import get_current_user, get_optional_current_user
    from config import EMBEDDING_MODEL_NAME
    from database import get_db
    from embeddings import encode_query
    from features import load_chronological_episodic_dataset
    from models import (
        DailyPlan,
        Feedback,
        Memory,
        MemoryEmbedding,
        MemoryOwnership,
        MemoryType,
        OAuthToken,
        PredictionRecord,
        ProactiveRecommendation,
        ProactiveReminder,
        SimulationLog,
        User,
        UserGoal,
        UserPreference,
        UserProfile,
    )
    from profiling import compute_time_window, get_user_profile, infer_category_from_text
    from retrieval import get_accessible_memories

router = APIRouter(tags=["app_data"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clean_json(val: Any) -> Any:
    if isinstance(val, float) and not math.isfinite(val):
        return None
    if isinstance(val, dict):
        return {k: _clean_json(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_json(v) for v in val]
    return val


class CreateMemoryRequest(BaseModel):
    memory_type: Literal["semantic", "episodic", "behavioral"]
    content: str = Field(..., min_length=3, max_length=2000)
    category: Optional[str] = Field(default=None, max_length=64)
    is_inferred: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    date: Optional[str] = Field(default=None, max_length=32)


class UpdateMemoryRequest(BaseModel):
    content: Optional[str] = Field(default=None, min_length=3, max_length=2000)
    is_inferred: Optional[bool] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    category: Optional[str] = Field(default=None, max_length=64)


class CreateGoalRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    category: str = Field(default="Personal", min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=1000)
    target_date: Optional[str] = Field(default=None, max_length=32)
    progress_pct: int = Field(default=0, ge=0, le=100)


class UpdateGoalRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    category: Optional[str] = Field(default=None, min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=1000)
    target_date: Optional[str] = Field(default=None, max_length=32)
    progress_pct: Optional[int] = Field(default=None, ge=0, le=100)
    status: Optional[Literal["active", "completed", "paused", "archived"]] = None


class ClearPrivateDataRequest(BaseModel):
    confirm: bool = False


@router.get("/memories/summary")
def memories_summary(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    user_id = current_user.id if current_user else None
    accessible = get_accessible_memories(db, user_id=user_id)
    owned_ids = set()
    if user_id:
        owned_ids = {
            r[0]
            for r in db.query(MemoryOwnership.memory_id)
            .filter(MemoryOwnership.user_id == user_id)
            .all()
        }

    total = len(accessible)
    semantic_count = sum(1 for m in accessible if m.memory_type == MemoryType.SEMANTIC)
    episodic_count = sum(1 for m in accessible if m.memory_type == MemoryType.EPISODIC)
    behavioral_count = sum(1 for m in accessible if m.memory_type == MemoryType.BEHAVIORAL)
    inferred_count = sum(1 for m in accessible if m.is_inferred)
    verified_count = total - inferred_count
    embedded_count = (
        db.query(MemoryEmbedding)
        .filter(MemoryEmbedding.model_name == EMBEDDING_MODEL_NAME)
        .count()
    )

    return {
        "total_memories": total,
        "semantic_count": semantic_count,
        "episodic_count": episodic_count,
        "behavioral_count": behavioral_count,
        "inferred_count": inferred_count,
        "verified_count": verified_count,
        "verified_ratio_pct": round((verified_count / total) * 100.0, 1) if total else 0.0,
        "private_count": len(owned_ids),
        "shared_baseline_count": total - len(owned_ids),
        "embedded_records": embedded_count,
    }


@router.post("/memories", status_code=status.HTTP_201_CREATED)
def create_private_memory(
    payload: CreateMemoryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    clean_content = payload.content.strip()
    if not clean_content:
        raise HTTPException(status_code=400, detail="Memory content cannot be blank.")

    m_type = MemoryType(payload.memory_type)
    category = (payload.category or "").strip() or infer_category_from_text(clean_content)
    date_val = (payload.date or "").strip() or _utcnow().strftime("%Y-%m-%d")

    mem = Memory(
        memory_type=m_type,
        content=clean_content,
        metadata_={
            "category": category,
            "date": date_val,
            "source": "user_created",
        },
        is_inferred=payload.is_inferred,
        confidence=payload.confidence,
    )
    db.add(mem)
    db.flush()

    ownership = MemoryOwnership(memory_id=mem.id, user_id=current_user.id)
    db.add(ownership)

    vec, model_name, _ = encode_query(clean_content)
    content_hash = hashlib.sha256(clean_content.encode("utf-8")).hexdigest()
    emb = MemoryEmbedding(
        memory_id=mem.id,
        model_name=model_name,
        content_hash=content_hash,
        embedding=vec,
        dimension=len(vec),
    )
    db.add(emb)
    db.commit()
    db.refresh(mem)

    return {
        "id": mem.id,
        "memory_type": mem.memory_type.value,
        "content": mem.content,
        "metadata": _clean_json(mem.metadata_),
        "is_inferred": mem.is_inferred,
        "confidence": mem.confidence,
        "is_private": True,
        "embedding_model": model_name,
        "created_at": mem.created_at,
    }


@router.patch("/memories/{memory_id}")
def update_private_memory(
    memory_id: str,
    payload: UpdateMemoryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mem = db.query(Memory).filter(Memory.id == memory_id).first()
    if mem is None:
        raise HTTPException(status_code=404, detail="Memory not found.")

    owner = (
        db.query(MemoryOwnership)
        .filter(
            MemoryOwnership.memory_id == memory_id,
            MemoryOwnership.user_id == current_user.id,
        )
        .first()
    )
    if owner is None:
        raise HTTPException(
            status_code=403,
            detail="Only user-owned private memories can be modified; shared baseline memories are preserved.",
        )

    if payload.content is not None:
        clean_content = payload.content.strip()
        if not clean_content:
            raise HTTPException(status_code=400, detail="Content cannot be blank.")
        mem.content = clean_content
        vec, model_name, _ = encode_query(clean_content)
        content_hash = hashlib.sha256(clean_content.encode("utf-8")).hexdigest()
        existing_emb = (
            db.query(MemoryEmbedding)
            .filter(
                MemoryEmbedding.memory_id == mem.id,
                MemoryEmbedding.model_name == model_name,
            )
            .first()
        )
        if existing_emb:
            existing_emb.embedding = vec
            existing_emb.content_hash = content_hash
        else:
            db.add(
                MemoryEmbedding(
                    memory_id=mem.id,
                    model_name=model_name,
                    content_hash=content_hash,
                    embedding=vec,
                    dimension=len(vec),
                )
            )
    if payload.is_inferred is not None:
        mem.is_inferred = payload.is_inferred
    if payload.confidence is not None:
        mem.confidence = payload.confidence
    if payload.category is not None:
        meta = dict(mem.metadata_ or {})
        meta["category"] = payload.category.strip()
        mem.metadata_ = meta

    db.commit()
    db.refresh(mem)
    return {
        "id": mem.id,
        "memory_type": mem.memory_type.value,
        "content": mem.content,
        "metadata": _clean_json(mem.metadata_),
        "is_inferred": mem.is_inferred,
        "confidence": mem.confidence,
    }


@router.delete("/memories/{memory_id}")
def delete_private_memory(
    memory_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mem = db.query(Memory).filter(Memory.id == memory_id).first()
    if mem is None:
        raise HTTPException(status_code=404, detail="Memory not found.")

    owner = (
        db.query(MemoryOwnership)
        .filter(
            MemoryOwnership.memory_id == memory_id,
            MemoryOwnership.user_id == current_user.id,
        )
        .first()
    )
    if owner is None:
        raise HTTPException(
            status_code=403,
            detail="Only user-owned private memories can be deleted; shared baseline memories are preserved.",
        )

    db.query(MemoryEmbedding).filter(MemoryEmbedding.memory_id == memory_id).delete(
        synchronize_session=False
    )
    db.delete(owner)
    db.delete(mem)
    db.commit()
    return {"status": "deleted", "id": memory_id}


def _serialize_goal(g: UserGoal) -> Dict[str, Any]:
    return {
        "id": g.id,
        "title": g.title,
        "category": g.category,
        "description": g.description,
        "target_date": g.target_date,
        "progress_pct": g.progress_pct,
        "status": g.status,
        "created_at": g.created_at.isoformat() if g.created_at else None,
        "updated_at": g.updated_at.isoformat() if g.updated_at else None,
    }


@router.get("/goals")
def list_goals(
    status_filter: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(UserGoal).filter(UserGoal.user_id == current_user.id)
    if status_filter:
        query = query.filter(UserGoal.status == status_filter.strip().lower())
    rows = query.order_by(UserGoal.created_at.desc()).all()
    return [_serialize_goal(r) for r in rows]


@router.post("/goals", status_code=status.HTTP_201_CREATED)
def create_goal(
    payload: CreateGoalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Goal title cannot be blank.")
    goal_status = "completed" if payload.progress_pct >= 100 else "active"
    goal = UserGoal(
        user_id=current_user.id,
        title=title,
        category=payload.category.strip() or "Personal",
        description=payload.description.strip() if payload.description else None,
        target_date=payload.target_date.strip() if payload.target_date else None,
        progress_pct=payload.progress_pct,
        status=goal_status,
    )
    db.add(goal)
    db.commit()
    db.refresh(goal)
    return _serialize_goal(goal)


@router.patch("/goals/{goal_id}")
def update_goal(
    goal_id: str,
    payload: UpdateGoalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    goal = (
        db.query(UserGoal)
        .filter(UserGoal.id == goal_id, UserGoal.user_id == current_user.id)
        .first()
    )
    if goal is None:
        raise HTTPException(status_code=404, detail="Goal not found.")

    if payload.title is not None:
        clean_title = payload.title.strip()
        if not clean_title:
            raise HTTPException(status_code=400, detail="Goal title cannot be blank.")
        goal.title = clean_title
    if payload.category is not None:
        goal.category = payload.category.strip() or goal.category
    if payload.description is not None:
        goal.description = payload.description.strip()
    if payload.target_date is not None:
        goal.target_date = payload.target_date.strip() or None
    if payload.progress_pct is not None:
        goal.progress_pct = payload.progress_pct
        if payload.progress_pct >= 100 and payload.status is None:
            goal.status = "completed"
    if payload.status is not None:
        goal.status = payload.status
        if payload.status == "completed" and payload.progress_pct is None:
            goal.progress_pct = 100

    db.commit()
    db.refresh(goal)
    return _serialize_goal(goal)


@router.delete("/goals/{goal_id}")
def delete_goal(
    goal_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    goal = (
        db.query(UserGoal)
        .filter(UserGoal.id == goal_id, UserGoal.user_id == current_user.id)
        .first()
    )
    if goal is None:
        raise HTTPException(status_code=404, detail="Goal not found.")
    db.delete(goal)
    db.commit()
    return {"status": "deleted", "id": goal_id}


@router.get("/knowledge/graph")
def knowledge_graph(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Construct a data-driven knowledge graph strictly from accessible stored memories
    and (when signed in) the user's actual goals. No relationships are fabricated.
    """
    user_id = current_user.id if current_user else None
    accessible = get_accessible_memories(db, user_id=user_id)

    cat_counts: Counter = Counter()
    cat_completed: Counter = Counter()
    semantic_items: List[Memory] = []
    behavioral_items: List[Memory] = []

    for mem in accessible:
        meta = mem.metadata_ or {}
        cat = str(meta.get("category") or infer_category_from_text(mem.content or ""))
        cat_counts[cat] += 1
        if mem.memory_type == MemoryType.EPISODIC:
            if "did not complete" not in (mem.content or "").lower():
                cat_completed[cat] += 1
        elif mem.memory_type == MemoryType.SEMANTIC:
            semantic_items.append(mem)
        elif mem.memory_type == MemoryType.BEHAVIORAL:
            behavioral_items.append(mem)

    nodes: List[Dict[str, Any]] = [
        {
            "id": "twin-core",
            "label": "Alter Digital Twin",
            "kind": "core",
            "count": len(accessible),
        }
    ]
    edges: List[Dict[str, Any]] = []

    for cat, cnt in cat_counts.most_common(12):
        cid = f"cat:{cat}"
        nodes.append(
            {
                "id": cid,
                "label": cat,
                "kind": "category",
                "count": cnt,
                "completed_count": cat_completed[cat],
            }
        )
        edges.append(
            {
                "source": "twin-core",
                "target": cid,
                "relation": "tracks_category",
                "weight": cnt,
            }
        )

    for mem in semantic_items[:15]:
        nid = f"sem:{mem.id}"
        cat = str((mem.metadata_ or {}).get("category") or infer_category_from_text(mem.content or ""))
        nodes.append(
            {
                "id": nid,
                "label": mem.content,
                "kind": "semantic",
                "is_inferred": bool(mem.is_inferred),
                "confidence": _clean_json(mem.confidence),
            }
        )
        edges.append(
            {
                "source": f"cat:{cat}" if cat in cat_counts else "twin-core",
                "target": nid,
                "relation": "semantic_rule",
                "weight": 1,
            }
        )

    for mem in behavioral_items[:15]:
        nid = f"beh:{mem.id}"
        cat = str((mem.metadata_ or {}).get("category") or infer_category_from_text(mem.content or ""))
        nodes.append(
            {
                "id": nid,
                "label": mem.content,
                "kind": "behavioral",
                "is_inferred": bool(mem.is_inferred),
                "confidence": _clean_json(mem.confidence),
            }
        )
        edges.append(
            {
                "source": f"cat:{cat}" if cat in cat_counts else "twin-core",
                "target": nid,
                "relation": "observed_behavior",
                "weight": 1,
            }
        )

    if user_id:
        goals = (
            db.query(UserGoal)
            .filter(UserGoal.user_id == user_id)
            .order_by(UserGoal.created_at.desc())
            .limit(10)
            .all()
        )
        for g in goals:
            gid = f"goal:{g.id}"
            nodes.append(
                {
                    "id": gid,
                    "label": g.title,
                    "kind": "goal",
                    "status": g.status,
                    "progress_pct": g.progress_pct,
                }
            )
            edges.append(
                {
                    "source": f"cat:{g.category}" if g.category in cat_counts else "twin-core",
                    "target": gid,
                    "relation": "aligns_with_goal",
                    "weight": 1,
                }
            )

    return {
        "nodes": nodes,
        "edges": edges,
        "topics": [
            {
                "topic": cat,
                "memory_count": cnt,
                "completed_count": cat_completed[cat],
            }
            for cat, cnt in cat_counts.most_common()
        ],
    }


@router.get("/timeline")
def timeline_events(
    limit: int = 80,
    event_type: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    user_id = current_user.id if current_user else None
    clamped = max(1, min(int(limit or 80), 200))
    items: List[Dict[str, Any]] = []

    accessible = get_accessible_memories(db, user_id=user_id)
    for m in accessible:
        mtype = m.memory_type.value
        if event_type and event_type != "all" and event_type != mtype:
            continue
        meta = m.metadata_ or {}
        date_str = str(meta.get("date") or (m.created_at.strftime("%Y-%m-%d") if m.created_at else ""))
        items.append(
            {
                "id": m.id,
                "event_type": mtype,
                "category": str(meta.get("category") or infer_category_from_text(m.content or "")),
                "date": date_str,
                "title": m.content,
                "is_inferred": bool(m.is_inferred),
                "sort_key": f"{date_str}T{str(meta.get('start_time') or '00:00')}",
            }
        )

    if user_id and event_type in (None, "all", "prediction"):
        preds = (
            db.query(PredictionRecord)
            .filter(PredictionRecord.user_id == user_id)
            .order_by(PredictionRecord.created_at.desc())
            .limit(40)
            .all()
        )
        for p in preds:
            dstr = p.created_at.strftime("%Y-%m-%d") if p.created_at else ""
            items.append(
                {
                    "id": p.id,
                    "event_type": "prediction",
                    "category": "Decision",
                    "date": dstr,
                    "title": f"{p.scenario} -> {p.predicted_action}",
                    "is_inferred": not bool(p.outcome_verified),
                    "sort_key": p.created_at.isoformat() if p.created_at else dstr,
                }
            )

    items.sort(key=lambda r: r["sort_key"], reverse=True)
    return {"count": len(items[:clamped]), "items": items[:clamped]}


@router.get("/insights/summary")
def insights_summary(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    episodic = load_chronological_episodic_dataset(db)
    by_category: Dict[str, Dict[str, Any]] = {}
    by_time_window: Dict[str, Dict[str, Any]] = {}
    weekday_stats = {"weekday_total": 0, "weekday_completed": 0, "weekend_total": 0, "weekend_completed": 0}

    for ev in episodic:
        cat = ev["category"]
        if cat not in by_category:
            by_category[cat] = {"category": cat, "total": 0, "completed": 0, "incomplete": 0}
        by_category[cat]["total"] += 1
        if ev["completed"] == 1:
            by_category[cat]["completed"] += 1
        else:
            by_category[cat]["incomplete"] += 1

        tw = compute_time_window(ev["hour_of_day"])
        if tw not in by_time_window:
            by_time_window[tw] = {"time_window": tw, "total": 0, "completed": 0}
        by_time_window[tw]["total"] += 1
        by_time_window[tw]["completed"] += int(ev["completed"])

        if ev["day_of_week_num"] >= 5:
            weekday_stats["weekend_total"] += 1
            weekday_stats["weekend_completed"] += int(ev["completed"])
        else:
            weekday_stats["weekday_total"] += 1
            weekday_stats["weekday_completed"] += int(ev["completed"])

    categories_list = []
    for row in by_category.values():
        row["completion_rate_pct"] = round((row["completed"] / max(1, row["total"])) * 100.0, 1)
        categories_list.append(row)
    categories_list.sort(key=lambda x: x["total"], reverse=True)

    windows_list = []
    for row in by_time_window.values():
        row["completion_rate_pct"] = round((row["completed"] / max(1, row["total"])) * 100.0, 1)
        windows_list.append(row)

    # First-half vs second-half chronological change over the 60-day dataset
    mid = len(episodic) // 2
    first_half_rate = (
        round((sum(e["completed"] for e in episodic[:mid]) / max(1, mid)) * 100.0, 1)
        if episodic
        else 0.0
    )
    second_half_rate = (
        round((sum(e["completed"] for e in episodic[mid:]) / max(1, len(episodic) - mid)) * 100.0, 1)
        if episodic
        else 0.0
    )

    user_profile = None
    user_predictions_count = 0
    user_verified_count = 0
    if current_user:
        user_profile = get_user_profile(current_user.id, db)
        user_predictions_count = (
            db.query(PredictionRecord)
            .filter(PredictionRecord.user_id == current_user.id)
            .count()
        )
        user_verified_count = (
            db.query(PredictionRecord)
            .filter(
                PredictionRecord.user_id == current_user.id,
                PredictionRecord.outcome_verified == True,
            )
            .count()
        )

    return {
        "episodic_total": len(episodic),
        "categories": categories_list,
        "time_windows": windows_list,
        "weekday_vs_weekend": weekday_stats,
        "chronological_shift": {
            "first_half_completion_pct": first_half_rate,
            "second_half_completion_pct": second_half_rate,
            "delta_pct": round(second_half_rate - first_half_rate, 1),
        },
        "user_profile": user_profile,
        "user_prediction_stats": {
            "authenticated": current_user is not None,
            "total_predictions": user_predictions_count,
            "verified_outcomes": user_verified_count,
        },
    }


@router.get("/account/export")
def export_user_data(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    owned_ids = [
        r[0]
        for r in db.query(MemoryOwnership.memory_id)
        .filter(MemoryOwnership.user_id == current_user.id)
        .all()
    ]
    private_mems = (
        db.query(Memory).filter(Memory.id.in_(owned_ids)).all() if owned_ids else []
    )
    goals = db.query(UserGoal).filter(UserGoal.user_id == current_user.id).all()
    fb_rows = db.query(Feedback).filter(Feedback.user_id == current_user.id).all()
    pred_rows = (
        db.query(PredictionRecord)
        .filter(PredictionRecord.user_id == current_user.id)
        .all()
    )
    cal_connected = (
        db.query(OAuthToken)
        .filter(OAuthToken.user_id == current_user.id, OAuthToken.provider == "google")
        .first()
        is not None
    )

    return {
        "exported_at": _utcnow().isoformat(),
        "account": {
            "user_id": current_user.id,
            "email": current_user.email,
            "google_calendar_connected": cal_connected,
        },
        "profile": get_user_profile(current_user.id, db),
        "goals": [_serialize_goal(g) for g in goals],
        "private_memories": [
            {
                "id": m.id,
                "memory_type": m.memory_type.value,
                "content": m.content,
                "metadata": _clean_json(m.metadata_),
                "is_inferred": m.is_inferred,
                "confidence": m.confidence,
            }
            for m in private_mems
        ],
        "feedback": [
            {
                "id": f.id,
                "scenario": f.scenario,
                "chosen_action": f.chosen_action,
                "correct": f.correct,
                "timestamp": f.timestamp.isoformat() if f.timestamp else None,
            }
            for f in fb_rows
        ],
        "predictions": [
            {
                "prediction_id": p.id,
                "scenario": p.scenario,
                "predicted_action": p.predicted_action,
                "actual_outcome": p.actual_outcome,
                "outcome_verified": p.outcome_verified,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in pred_rows
        ],
    }


@router.post("/account/clear-private-data")
def clear_user_private_data(
    payload: ClearPrivateDataRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not payload.confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation (confirm=true) is required before deleting private data.",
        )

    db.query(ProactiveReminder).filter(ProactiveReminder.user_id == current_user.id).delete(synchronize_session=False)
    db.query(ProactiveRecommendation).filter(ProactiveRecommendation.user_id == current_user.id).delete(synchronize_session=False)
    db.query(DailyPlan).filter(DailyPlan.user_id == current_user.id).delete(synchronize_session=False)
    db.query(Feedback).filter(Feedback.user_id == current_user.id).delete(synchronize_session=False)
    db.query(PredictionRecord).filter(PredictionRecord.user_id == current_user.id).delete(synchronize_session=False)
    db.query(SimulationLog).filter(SimulationLog.user_id == current_user.id).delete(synchronize_session=False)
    db.query(UserPreference).filter(UserPreference.user_id == current_user.id).delete(synchronize_session=False)
    db.query(UserProfile).filter(UserProfile.user_id == current_user.id).delete(synchronize_session=False)
    db.query(UserGoal).filter(UserGoal.user_id == current_user.id).delete(synchronize_session=False)

    owned_ids = [
        r[0]
        for r in db.query(MemoryOwnership.memory_id)
        .filter(MemoryOwnership.user_id == current_user.id)
        .all()
    ]
    db.query(MemoryOwnership).filter(MemoryOwnership.user_id == current_user.id).delete(synchronize_session=False)
    if owned_ids:
        db.query(MemoryEmbedding).filter(MemoryEmbedding.memory_id.in_(owned_ids)).delete(synchronize_session=False)
        db.query(Memory).filter(Memory.id.in_(owned_ids)).delete(synchronize_session=False)

    db.commit()
    return {
        "status": "cleared",
        "deleted_private_memories": len(owned_ids),
        "shared_baseline_preserved": True,
    }
