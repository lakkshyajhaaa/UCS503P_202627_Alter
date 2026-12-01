from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import NullPool
import os
import shutil

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _is_serverless() -> bool:
    return bool(
        os.environ.get("VERCEL")
        or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
        or not os.access(BASE_DIR, os.W_OK)
    )


def _resolve_database_url() -> str:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        if env_url.startswith("postgres://"):
            return "postgresql://" + env_url[len("postgres://") :]
        return env_url

    candidate_paths = [
        os.path.join(BASE_DIR, "alter_db.sqlite"),
        os.path.join(os.getcwd(), "code", "src", "alter_db.sqlite"),
        os.path.join(os.getcwd(), "alter_db.sqlite"),
        "/tmp/alter_db.sqlite",
    ]

    source_db = None
    for p in candidate_paths:
        if os.path.exists(p) and os.path.getsize(p) > 0:
            source_db = p
            break

    # On Vercel / AWS Lambda, /var/task is read-only; copy to /tmp for safe SQLite locking
    if _is_serverless():
        target_db = "/tmp/alter_db.sqlite"
        if source_db and source_db != target_db:
            if not os.path.exists(target_db) or os.path.getsize(target_db) == 0:
                try:
                    shutil.copyfile(source_db, target_db)
                except Exception as e:
                    print(f"Warning copying DB to /tmp: {e}")
        db_path = (
            target_db
            if os.path.exists(target_db)
            else (source_db or os.path.join(BASE_DIR, "alter_db.sqlite"))
        )
    else:
        db_path = source_db if source_db else os.path.join(BASE_DIR, "alter_db.sqlite")

    return f"sqlite:///{db_path}"


SQLALCHEMY_DATABASE_URL = _resolve_database_url()
IS_SQLITE = SQLALCHEMY_DATABASE_URL.startswith("sqlite")

engine_kwargs = {}
if IS_SQLITE:
    engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    engine_kwargs["pool_pre_ping"] = True
    if _is_serverless():
        engine_kwargs["poolclass"] = NullPool

engine = create_engine(SQLALCHEMY_DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def ensure_tables_created() -> None:
    """Idempotently create missing tables (e.g. on a fresh PostgreSQL deployment)."""
    if __package__:
        from . import models  # noqa: F401
    else:
        import models  # noqa: F401
    Base.metadata.create_all(bind=engine, checkfirst=True)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
