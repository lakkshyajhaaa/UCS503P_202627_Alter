import enum
import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    UniqueConstraint,
)

if __package__:
    from .database import Base
else:
    from database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Existing MemoryType enum (preserved)
class MemoryType(enum.Enum):
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    BEHAVIORAL = "behavioral"


# Existing Memory model (unchanged fields and table name)
class Memory(Base):
    __tablename__ = "memories"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    memory_type = Column(Enum(MemoryType), nullable=False)
    content = Column(String, nullable=False)
    embedding = Column(JSON)
    metadata_ = Column("metadata", JSON, default={})
    is_inferred = Column(Boolean, default=False)
    confidence = Column(Float, default=1.0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ------------------- Phase 1 User, OAuth & Feedback Models -------------------
class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


class OAuthToken(Base):
    __tablename__ = "oauth_tokens"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_oauth_user_provider"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String, nullable=False, default="google")
    encrypted_access_token = Column(LargeBinary, nullable=False)
    encrypted_refresh_token = Column(LargeBinary, nullable=True)
    scope = Column(String, nullable=True)
    auto_sync_enabled = Column(Boolean, default=True, nullable=False)
    sync_token = Column(String, nullable=True)
    last_synced_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class Feedback(Base):
    __tablename__ = "feedback"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    prediction_id = Column(String, nullable=True, index=True)
    scenario = Column(String, nullable=False)
    prediction = Column(String, nullable=False)
    chosen_action = Column(String, nullable=False)
    reason = Column(String, nullable=True)
    outcome = Column(String, nullable=True)
    correct = Column(Boolean, nullable=False, default=True)
    dedup_hash = Column(String, nullable=True, index=True)
    weight = Column(Float, nullable=False, default=1.0)
    timestamp = Column(DateTime, default=_utcnow)


# ------------------- Phase 2 Semantic Memory & Context Models -------------------
class MemoryEmbedding(Base):
    __tablename__ = "memory_embeddings"
    __table_args__ = (
        UniqueConstraint("memory_id", "model_name", name="uq_memory_embedding_model"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    memory_id = Column(String, ForeignKey("memories.id"), nullable=False, index=True)
    model_name = Column(String, nullable=False, index=True)
    content_hash = Column(String, nullable=False, index=True)
    embedding = Column(JSON, nullable=False)
    dimension = Column(Integer, nullable=False, default=384)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class MemoryOwnership(Base):
    __tablename__ = "memory_ownership"

    memory_id = Column(String, ForeignKey("memories.id"), primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, default=_utcnow)


class SimulationLog(Base):
    __tablename__ = "simulation_logs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=True, index=True)
    scenario = Column(String, nullable=False)
    prediction = Column(String, nullable=False)
    confidence = Column(Float, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


# ------------------- Phase 3 Profiling, Prediction Tracking & ML Registry -------------------
class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id = Column(String, ForeignKey("users.id"), primary_key=True)
    preferred_categories = Column(JSON, nullable=False, default=dict)
    time_of_day_preferences = Column(JSON, nullable=False, default=dict)
    avg_completion_rate = Column(Float, nullable=False, default=0.0)
    behavioral_consistency = Column(Float, nullable=False, default=0.0)
    positive_feedback_count = Column(Integer, nullable=False, default=0)
    negative_feedback_count = Column(Integer, nullable=False, default=0)
    verified_outcome_count = Column(Integer, nullable=False, default=0)
    profile_summary = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class UserPreference(Base):
    __tablename__ = "user_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", "preference_key", name="uq_user_pref_key"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    preference_key = Column(String, nullable=False, index=True)
    preference_value = Column(String, nullable=False)
    weight = Column(Float, nullable=False, default=0.0)
    evidence_count = Column(Integer, nullable=False, default=1)
    contradiction_count = Column(Integer, nullable=False, default=0)
    last_updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class PredictionRecord(Base):
    __tablename__ = "prediction_records"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=True, index=True)
    scenario = Column(String, nullable=False)
    predicted_action = Column(String, nullable=False)
    predicted_label = Column(Integer, nullable=True)
    heuristic_confidence = Column(Float, nullable=False)
    model_probability = Column(Float, nullable=True)
    model_version = Column(String, nullable=True)
    features_snapshot = Column(JSON, nullable=True)
    actual_outcome = Column(String, nullable=True)
    actual_label = Column(Integer, nullable=True)
    outcome_verified = Column(Boolean, nullable=False, default=False)
    outcome_recorded_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class ModelRegistry(Base):
    __tablename__ = "model_registry"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    version = Column(String, unique=True, nullable=False, index=True)
    model_type = Column(String, nullable=False)
    data_source = Column(String, nullable=False)
    dataset_version = Column(String, nullable=True)
    feature_config = Column(JSON, nullable=True)
    limitations = Column(JSON, nullable=True)
    is_personalized = Column(Boolean, nullable=False, default=False)
    training_samples = Column(Integer, nullable=False)
    validation_samples = Column(Integer, nullable=False)
    metrics = Column(JSON, nullable=False)
    artifact_path = Column(String, nullable=False)
    is_active = Column(Boolean, nullable=False, default=False)
    promoted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    dataset_version = Column(String, nullable=False)
    dataset_audit = Column(JSON, nullable=False)
    split_summary = Column(JSON, nullable=False)
    comparison_results = Column(JSON, nullable=False)
    ablation_results = Column(JSON, nullable=False)
    permutation_importance = Column(JSON, nullable=False)
    best_model_name = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


# ------------------- Phase 4 Proactive Recommendations, Planning & Reminders -------------------
class ProactiveRecommendation(Base):
    __tablename__ = "proactive_recommendations"
    __table_args__ = (
        UniqueConstraint("user_id", "dedup_key", name="uq_rec_user_dedup"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    plan_date = Column(String, nullable=False, index=True)
    recommendation_type = Column(String, nullable=False)
    category = Column(String, nullable=False, default="General")
    title = Column(String, nullable=False)
    suggested_action = Column(String, nullable=False)
    reason = Column(String, nullable=False)
    priority = Column(String, nullable=False, default="medium")
    estimated_duration_min = Column(Integer, nullable=False, default=60)
    suggested_start = Column(String, nullable=True)
    suggested_end = Column(String, nullable=True)
    timezone = Column(String, nullable=False, default="UTC")
    heuristic_score = Column(Float, nullable=False, default=50.0)
    model_probability = Column(Float, nullable=True)
    model_version = Column(String, nullable=True)
    confidence_source = Column(String, nullable=False, default="heuristic_only")
    historical_evidence = Column(JSON, nullable=False, default=list)
    calendar_context = Column(JSON, nullable=False, default=dict)
    potential_conflicts = Column(JSON, nullable=False, default=list)
    status = Column(String, nullable=False, default="pending")
    user_response_reason = Column(String, nullable=True)
    modified_start = Column(String, nullable=True)
    modified_duration_min = Column(Integer, nullable=True)
    outcome_verified = Column(Boolean, nullable=False, default=False)
    actual_completed = Column(Boolean, nullable=True)
    outcome_notes = Column(String, nullable=True)
    calendar_event_id = Column(String, nullable=True)
    dedup_key = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class DailyPlan(Base):
    __tablename__ = "daily_plans"
    __table_args__ = (
        UniqueConstraint("user_id", "plan_date", name="uq_daily_plan_user_date"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    plan_date = Column(String, nullable=False, index=True)
    timezone = Column(String, nullable=False, default="UTC")
    summary = Column(JSON, nullable=False, default=dict)
    plan_items = Column(JSON, nullable=False, default=list)
    free_slots = Column(JSON, nullable=False, default=list)
    conflicts = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class ProactiveReminder(Base):
    __tablename__ = "proactive_reminders"
    __table_args__ = (
        UniqueConstraint("user_id", "dedup_key", name="uq_reminder_user_dedup"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    reminder_type = Column(String, nullable=False)
    title = Column(String, nullable=False)
    message = Column(String, nullable=False)
    due_at = Column(DateTime, nullable=False, index=True)
    priority = Column(String, nullable=False, default="medium")
    status = Column(String, nullable=False, default="pending")
    related_recommendation_id = Column(
        String, ForeignKey("proactive_recommendations.id"), nullable=True
    )
    requires_confirmation = Column(Boolean, nullable=False, default=False)
    dedup_key = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


# ------------------- Phase 6 Persistent OAuth State & Goals -------------------
class OAuthState(Base):
    __tablename__ = "oauth_states"

    nonce = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    consumed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class UserGoal(Base):
    __tablename__ = "user_goals"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String, nullable=False)
    category = Column(String, nullable=False, default="Personal")
    description = Column(String, nullable=True)
    target_date = Column(String, nullable=True)
    progress_pct = Column(Integer, nullable=False, default=0)
    status = Column(String, nullable=False, default="active")
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)
