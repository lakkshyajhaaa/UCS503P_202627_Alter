import base64
import hashlib
import os
import warnings
from cryptography.fernet import Fernet
from dotenv import load_dotenv

load_dotenv()


def _dev_fernet_key() -> str:
    """Deterministic valid 32-byte url-safe base64 key for local dev only."""
    digest = hashlib.sha256(b"alter-ai-twin-dev-fernet-key-v1").digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


def _load_encryption_key() -> bytes:
    raw = os.getenv("ENCRYPTION_KEY", "").strip()
    if not raw:
        warnings.warn(
            "ENCRYPTION_KEY not set in environment; using deterministic development key.",
            RuntimeWarning,
            stacklevel=2,
        )
        return _dev_fernet_key().encode("ascii")

    key_bytes = raw.encode("ascii")
    try:
        Fernet(key_bytes)
        return key_bytes
    except Exception as exc:
        raise ValueError(
            "ENCRYPTION_KEY must be a valid 32-byte URL-safe base64-encoded Fernet key."
        ) from exc


JWT_SECRET: str = os.getenv("JWT_SECRET", "").strip()
if not JWT_SECRET:
    warnings.warn(
        "JWT_SECRET not set in environment; using development fallback secret.",
        RuntimeWarning,
        stacklevel=2,
    )
    JWT_SECRET = "alter-ai-twin-dev-jwt-secret-change-in-production"

JWT_ALGORITHM: str = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))

ENCRYPTION_KEY: bytes = _load_encryption_key()

if JWT_SECRET.encode("utf-8") == ENCRYPTION_KEY:
    raise ValueError("JWT_SECRET and ENCRYPTION_KEY must be separate secrets.")

_IS_SERVERLESS: bool = bool(
    os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME")
)

GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI: str = os.getenv(
    "GOOGLE_REDIRECT_URI",
    "http://localhost:8000/api/auth/google/callback",
).strip()
OAUTH_COOKIE_SECURE: bool = (
    os.getenv("OAUTH_COOKIE_SECURE", "true" if os.getenv("VERCEL") else "false").lower()
    == "true"
)

# Phase 2 Semantic Embedding configuration
EMBEDDING_MODEL_NAME: str = os.getenv(
    "EMBEDDING_MODEL_NAME",
    "sentence-transformers/all-MiniLM-L6-v2",
).strip()
EMBEDDING_DEVICE: str = os.getenv("EMBEDDING_DEVICE", "cpu").strip()
EMBEDDING_LOCAL_ONLY: bool = (
    os.getenv("EMBEDDING_LOCAL_ONLY", "false").lower() == "true"
)
EMBEDDING_DIMENSION: int = int(os.getenv("EMBEDDING_DIMENSION", "384"))

# Phase 3 Continuous Learning & Admin controls
ADMIN_EMAILS: list[str] = [
    e.strip().lower()
    for e in os.getenv("ADMIN_EMAILS", "").split(",")
    if e.strip()
]
MIN_FEEDBACK_TRAINING_SAMPLES: int = int(os.getenv("MIN_FEEDBACK_TRAINING_SAMPLES", "20"))
MIN_EPISODIC_TRAINING_SAMPLES: int = int(os.getenv("MIN_EPISODIC_TRAINING_SAMPLES", "100"))
_DEFAULT_ARTIFACTS_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "model_artifacts"
)
if _IS_SERVERLESS or not os.access(os.path.dirname(_DEFAULT_ARTIFACTS_DIR), os.W_OK):
    _DEFAULT_ARTIFACTS_DIR = "/tmp/alter_model_artifacts"
MODEL_ARTIFACTS_DIR: str = os.getenv(
    "MODEL_ARTIFACTS_DIR",
    _DEFAULT_ARTIFACTS_DIR,
).strip()

# Phase 4 Proactive Intelligence & Local Reminder Scheduler configuration
DEFAULT_TIMEZONE: str = os.getenv("DEFAULT_TIMEZONE", "UTC").strip()
REMINDER_POLL_INTERVAL_SECONDS: int = int(
    os.getenv("REMINDER_POLL_INTERVAL_SECONDS", "60")
)
DISABLE_BACKGROUND_SCHEDULER: bool = (
    os.getenv(
        "DISABLE_BACKGROUND_SCHEDULER",
        "true" if _IS_SERVERLESS else "false",
    ).lower()
    == "true"
)
CORS_ORIGINS: list[str] = [
    o.strip()
    for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000",
    ).split(",")
    if o.strip()
]


def get_fernet() -> Fernet:
    """Return a Fernet instance initialized with the configured ENCRYPTION_KEY."""
    return Fernet(ENCRYPTION_KEY)
