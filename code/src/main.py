import asyncio
import sys
import os
import math
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional
from pydantic import BaseModel

# Robust sys.path injection for local development and Vercel serverless execution.
# Avoid placing _current_dir on sys.path when imported as a package so code/src/calendar.py
# never shadows Python's standard library calendar module.
_current_dir = os.path.dirname(os.path.abspath(__file__))
_code_dir = os.path.dirname(_current_dir)
_root_dir = os.path.dirname(_code_dir)

for _p in ([_code_dir, _root_dir] if __package__ else [_current_dir, _code_dir, _root_dir]):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)

if __package__:
    from .config import CORS_ORIGINS, EMBEDDING_MODEL_NAME
    from .database import ensure_tables_created, get_db
    from .models import (
        EvaluationRun,
        Memory,
        MemoryEmbedding,
        MemoryType,
        ModelRegistry,
        PredictionRecord,
        User,
        UserGoal,
    )
    from .auth_routes import (
        get_optional_current_user,
        require_admin_user,
        router as auth_router,
    )
    from .app_routes import router as app_router
    from .feedback_routes import router as feedback_router
    from .calendar_routes import router as calendar_router
    from .ml_routes import router as ml_router
    from .proactive_routes import router as proactive_router
    from .embeddings import backfill_memory_embeddings, encode_query, get_embedding_status
    from .prediction import predict_decision
    from .reminders import start_reminder_scheduler, stop_reminder_scheduler
    from .retrieval import get_accessible_memories, retrieve_semantic_memories
else:
    from config import CORS_ORIGINS, EMBEDDING_MODEL_NAME
    from database import ensure_tables_created, get_db
    from models import (
        EvaluationRun,
        Memory,
        MemoryEmbedding,
        MemoryType,
        ModelRegistry,
        PredictionRecord,
        User,
        UserGoal,
    )
    from auth_routes import (
        get_optional_current_user,
        require_admin_user,
        router as auth_router,
    )
    from app_routes import router as app_router
    from feedback_routes import router as feedback_router
    from calendar_routes import router as calendar_router
    from ml_routes import router as ml_router
    from proactive_routes import router as proactive_router
    from embeddings import backfill_memory_embeddings, encode_query, get_embedding_status
    from prediction import predict_decision
    from reminders import start_reminder_scheduler, stop_reminder_scheduler
    from retrieval import get_accessible_memories, retrieve_semantic_memories

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session


def _install_windows_socket_disconnect_guard() -> None:
    """Suppress benign Windows ProactorEventLoop [WinError 10054] noise on aborted client sockets."""
    if sys.platform != "win32":
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    prev_handler = loop.get_exception_handler()

    def _handler(target_loop, context):
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)) or getattr(exc, "winerror", None) == 10054:
            return
        if prev_handler is not None:
            prev_handler(target_loop, context)
        else:
            target_loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _install_windows_socket_disconnect_guard()
    ensure_tables_created()
    start_reminder_scheduler()
    try:
        yield
    finally:
        stop_reminder_scheduler()


app = FastAPI(title="Alter Twin Engine API", lifespan=lifespan)

app.include_router(auth_router, prefix="/api")
app.include_router(app_router, prefix="/api")
app.include_router(feedback_router, prefix="/api")
app.include_router(calendar_router, prefix="/api")
app.include_router(ml_router, prefix="/api")
app.include_router(proactive_router, prefix="/api")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


def encode_text(text: str) -> list:
    """
    Semantic text embedding helper backed by Sentence-Transformers (with offline fallback).
    """
    vec, _, _ = encode_query(text)
    return vec


@app.get("/")
def root_endpoint(request: Request):
    accept = request.headers.get("accept", "").lower()
    if "text/html" in accept:
        index_path = os.path.join(_code_dir, "landing", "index.html")
        if os.path.isfile(index_path):
            return FileResponse(index_path, media_type="text/html")
    return {"status": "online", "service": "Alter Twin Engine API", "version": "0.2.0"}


@app.get("/api")
def api_root_status():
    return {"status": "online", "service": "Alter Twin Engine API", "version": "0.2.0"}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    for candidate, mime in [
        (os.path.join(_root_dir, "assets", "favicon.png"), "image/png"),
        (os.path.join(_code_dir, "landing", "assets", "logo.webp"), "image/webp"),
    ]:
        if os.path.isfile(candidate):
            return FileResponse(candidate, media_type=mime)
    raise HTTPException(status_code=404, detail="Favicon not found")


@app.get("/overview")
@app.get("/api/overview")
def get_overview(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Returns real-time high-level metrics computed strictly from persisted database records.
    """
    user_id = current_user.id if current_user else None
    accessible = get_accessible_memories(db, user_id=user_id)
    total_memories = len(accessible)
    semantic_count = sum(1 for m in accessible if m.memory_type == MemoryType.SEMANTIC)
    episodic_count = sum(1 for m in accessible if m.memory_type == MemoryType.EPISODIC)
    behavioral_count = sum(1 for m in accessible if m.memory_type == MemoryType.BEHAVIORAL)
    inferred_count = sum(1 for m in accessible if m.is_inferred)
    verified_count = total_memories - inferred_count
    verified_ratio = round((verified_count / total_memories) * 100.0, 1) if total_memories else 0.0

    embedded_count = (
        db.query(MemoryEmbedding)
        .filter(MemoryEmbedding.model_name == EMBEDDING_MODEL_NAME)
        .count()
    )

    active_goals = 0
    recent_goals = []
    verified_outcomes = 0
    user_predictions = 0
    if current_user:
        goal_rows = (
            db.query(UserGoal)
            .filter(UserGoal.user_id == current_user.id, UserGoal.status == "active")
            .order_by(UserGoal.created_at.desc())
            .all()
        )
        active_goals = len(goal_rows)
        recent_goals = [
            {
                "id": g.id,
                "title": g.title,
                "category": g.category,
                "progress_pct": g.progress_pct,
                "target_date": g.target_date,
            }
            for g in goal_rows[:5]
        ]
        user_predictions = (
            db.query(PredictionRecord)
            .filter(PredictionRecord.user_id == current_user.id)
            .count()
        )
        verified_outcomes = (
            db.query(PredictionRecord)
            .filter(
                PredictionRecord.user_id == current_user.id,
                PredictionRecord.outcome_verified == True,
            )
            .count()
        )

    active_model = (
        db.query(ModelRegistry)
        .filter(ModelRegistry.is_active == True)
        .order_by(ModelRegistry.is_personalized.desc(), ModelRegistry.promoted_at.desc())
        .first()
    )
    latest_eval = (
        db.query(EvaluationRun)
        .order_by(EvaluationRun.created_at.desc())
        .first()
    )

    prediction_accuracy: Optional[float] = None
    model_scope = "untrained"
    if active_model and isinstance(active_model.metrics, dict):
        raw_acc = active_model.metrics.get("accuracy")
        if isinstance(raw_acc, (int, float)):
            prediction_accuracy = round(float(raw_acc) * 100.0, 1)
        model_scope = "personalized" if active_model.is_personalized else "synthetic_episodic_baseline"
    elif latest_eval and isinstance(latest_eval.comparison_results, list):
        best_row = next(
            (r for r in latest_eval.comparison_results if r.get("model_name") == latest_eval.best_model_name),
            None,
        )
        if best_row and isinstance(best_row.get("validation"), dict):
            raw_acc = best_row["validation"].get("accuracy")
            if isinstance(raw_acc, (int, float)):
                prediction_accuracy = round(float(raw_acc) * 100.0, 1)
            model_scope = "synthetic_evaluation_only"

    return {
        "authenticated": current_user is not None,
        "user_email": current_user.email if current_user else None,
        "metrics": {
            "total_memories": total_memories,
            "episodic_memories": episodic_count,
            "semantic_memories": semantic_count,
            "behavioral_memories": behavioral_count,
            "embedded_memories": embedded_count,
            "prediction_accuracy": prediction_accuracy,
            "prediction_accuracy_scope": model_scope,
            "active_goals": active_goals,
            "user_predictions": user_predictions,
            "verified_outcomes": verified_outcomes,
        },
        "semantic_insights": {
            "total_entities": semantic_count,
            "inferred_facts": inferred_count,
            "verified_ratio_pct": verified_ratio,
        },
        "active_goals_preview": recent_goals,
    }


def _sanitize_json(value):
    """Replace non-finite float values (NaN/Inf) with None for RFC-compliant JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json(v) for v in value]
    return value


@app.get("/memories/search")
@app.get("/api/memories/search")
def search_memories(
    q: str = "",
    memory_type: Optional[str] = None,
    limit: int = 10,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Semantic memory retrieval using vector cosine similarity.
    Isolates private user memories using optional authenticated user identity.
    """
    m_type: Optional[MemoryType] = None
    if memory_type:
        try:
            m_type = MemoryType(memory_type.lower())
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid memory type.")

    retrieval = retrieve_semantic_memories(
        query=q,
        db=db,
        user_id=current_user.id if current_user else None,
        memory_type=m_type,
        limit=limit,
    )
    return {
        "query": retrieval["query"],
        "count": retrieval["count"],
        "status": retrieval["status"],
        "embedding_model": retrieval["model_name"],
        "fallback_used": retrieval["fallback_used"],
        "results": [
            {
                "id": item["memory"].id,
                "content": item["memory"].content,
                "type": (
                    item["memory"].memory_type.value
                    if hasattr(item["memory"].memory_type, "value")
                    else str(item["memory"].memory_type)
                ),
                "metadata": _sanitize_json(item["memory"].metadata_),
                "is_inferred": item["memory"].is_inferred,
                "confidence": _sanitize_json(item["memory"].confidence),
                "similarity_score": item["similarity_score"],
                "created_at": item["memory"].created_at,
            }
            for item in retrieval["results"]
        ],
    }


@app.get("/memories/{memory_type}")
@app.get("/api/memories/{memory_type}")
def get_memories(
    memory_type: str,
    limit: int = 50,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Fetch memories by type (semantic, episodic, behavioral), optionally ranked by semantic query `q`.
    """
    try:
        m_type = MemoryType(memory_type.lower())
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid memory type.")

    user_id = current_user.id if current_user else None
    clamped_limit = max(1, min(int(limit or 50), 200))

    if q is not None and q.strip():
        retrieval = retrieve_semantic_memories(
            query=q,
            db=db,
            user_id=user_id,
            memory_type=m_type,
            limit=clamped_limit,
        )
        return [
            {
                "id": item["memory"].id,
                "content": item["memory"].content,
                "metadata": _sanitize_json(item["memory"].metadata_),
                "is_inferred": item["memory"].is_inferred,
                "confidence": _sanitize_json(item["memory"].confidence),
                "similarity_score": item["similarity_score"],
                "created_at": item["memory"].created_at,
            }
            for item in retrieval["results"]
        ]

    try:
        accessible = get_accessible_memories(db, user_id=user_id, memory_type=m_type)
        accessible.sort(key=lambda m: str(m.created_at or ""), reverse=True)
        memories = accessible[:clamped_limit]
        return [
            {
                "id": m.id,
                "content": m.content,
                "metadata": _sanitize_json(m.metadata_),
                "is_inferred": m.is_inferred,
                "confidence": _sanitize_json(m.confidence),
                "created_at": m.created_at,
            }
            for m in memories
        ]
    except Exception:
        return []


class SimulationRequest(BaseModel):
    scenario: str
    context: Optional[Dict[str, Any]] = None
    limit: int = 5


@app.post("/simulate")
@app.post("/api/simulate")
def simulate_decision(
    request: SimulationRequest,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Context-aware scenario prediction engine powered by semantic memory retrieval,
    user feedback integration, recent interaction context, and explainable confidence.
    """
    return predict_decision(
        scenario=request.scenario,
        db=db,
        user_id=current_user.id if current_user else None,
        context=request.context,
        limit=request.limit,
    )


@app.get("/api/embeddings/status")
def embedding_status(db: Session = Depends(get_db)):
    status_info = get_embedding_status()
    try:
        total_memories = db.query(Memory).count()
        embedded_count = db.query(MemoryEmbedding).count()
    except Exception:
        total_memories = 0
        embedded_count = 0
    status_info["total_memories"] = total_memories
    status_info["embedded_records"] = embedded_count
    return status_info


@app.post("/api/embeddings/backfill")
def trigger_embedding_backfill(
    force: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
):
    return backfill_memory_embeddings(db, force=force)


# Serve existing frontend from code/landing/ after all API routes
_landing_dir = os.path.join(_code_dir, "landing")
if os.path.isdir(_landing_dir):
    app.mount("/", StaticFiles(directory=_landing_dir, html=True), name="landing")
