import os
import shutil
import sys
import tempfile
from cryptography.fernet import Fernet
import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="alter_test_db_")
_TEST_ARTIFACTS_DIR = os.path.join(_TEST_TMP_DIR, "model_artifacts")
os.makedirs(_TEST_ARTIFACTS_DIR, exist_ok=True)
_PROD_DB = os.path.join(_REPO_ROOT, "code", "src", "alter_db.sqlite")
_TEST_DB = os.path.join(_TEST_TMP_DIR, "test_alter_db.sqlite")
shutil.copyfile(_PROD_DB, _TEST_DB)

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ["JWT_SECRET"] = "test-jwt-secret-key-separate-from-fernet"
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
os.environ["GOOGLE_CLIENT_ID"] = "test-google-client-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-google-client-secret"
os.environ["GOOGLE_REDIRECT_URI"] = "http://localhost:8000/api/auth/google/callback"
os.environ["OAUTH_COOKIE_SECURE"] = "false"
os.environ["EMBEDDING_LOCAL_ONLY"] = "true"
os.environ["MODEL_ARTIFACTS_DIR"] = _TEST_ARTIFACTS_DIR
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from fastapi.testclient import TestClient  # noqa: E402
from code.src.cache import clear_all_caches  # noqa: E402
from code.src.database import SessionLocal, engine  # noqa: E402
from code.src.embeddings import reset_embedding_state  # noqa: E402
from code.src.main import app  # noqa: E402
from code.src.ml_pipeline import clear_loaded_model_cache  # noqa: E402
from code.src.models import (  # noqa: E402
    DailyPlan,
    EvaluationRun,
    Feedback,
    Memory,
    MemoryEmbedding,
    MemoryOwnership,
    ModelRegistry,
    OAuthState,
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
from scripts.migrate_001_phase1_tables import run_migration  # noqa: E402
from scripts.migrate_002_phase2_semantic_memory import run_phase2_migration  # noqa: E402
from scripts.migrate_003_phase3_learning import run_phase3_migration  # noqa: E402
from scripts.migrate_004_phase4_proactive import run_phase4_migration  # noqa: E402
from scripts.migrate_005_phase5_evaluation import run_phase5_migration  # noqa: E402
from scripts.migrate_006_phase6_final import run_phase6_migration  # noqa: E402

run_migration(target_engine=engine)
run_phase2_migration(target_engine=engine, create_backup=False)
run_phase3_migration(target_engine=engine, create_backup=False)
run_phase4_migration(target_engine=engine, create_backup=False)
run_phase5_migration(target_engine=engine, create_backup=False)
run_phase6_migration(target_engine=engine, create_backup=False)


@pytest.fixture(autouse=True)
def reset_test_state():
    clear_all_caches()
    clear_loaded_model_cache()
    reset_embedding_state(clear_custom=True)
    db = SessionLocal()
    try:
        db.query(EvaluationRun).delete()
        db.query(ProactiveReminder).delete()
        db.query(ProactiveRecommendation).delete()
        db.query(DailyPlan).delete()
        db.query(Feedback).delete()
        db.query(PredictionRecord).delete()
        db.query(SimulationLog).delete()
        db.query(UserPreference).delete()
        db.query(UserProfile).delete()
        db.query(UserGoal).delete()
        db.query(ModelRegistry).delete()
        db.query(OAuthState).delete()
        db.query(OAuthToken).delete()
        owned_ids = [r[0] for r in db.query(MemoryOwnership.memory_id).all()]
        db.query(MemoryOwnership).delete()
        if owned_ids:
            db.query(MemoryEmbedding).filter(
                MemoryEmbedding.memory_id.in_(owned_ids)
            ).delete(synchronize_session=False)
            db.query(Memory).filter(Memory.id.in_(owned_ids)).delete(
                synchronize_session=False
            )
        db.query(User).delete()
        db.commit()
    finally:
        db.close()
    yield
    clear_all_caches()
    clear_loaded_model_cache()
    reset_embedding_state(clear_custom=True)


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def prod_db_path():
    return _PROD_DB
