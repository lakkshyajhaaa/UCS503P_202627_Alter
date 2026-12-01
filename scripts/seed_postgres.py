"""Idempotently initialize tables and seed baseline memories/embeddings into PostgreSQL.

Usage:
    DATABASE_URL="postgresql://..." python scripts/seed_postgres.py
"""
import argparse
import math
import os
import sys

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPTS_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

load_dotenv()

from code.src.database import Base  # noqa: E402
from code.src.models import Memory, MemoryEmbedding  # noqa: E402


def _normalize_db_url(raw_url: str) -> str:
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def _sanitize_json_value(value):
    """Convert non-standard JSON floats (NaN/Inf) to None for PostgreSQL JSON columns."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json_value(v) for v in value]
    return value


def _bulk_insert_missing(dst_db: Session, rows: list, batch_size: int) -> int:
    inserted = 0
    for idx in range(0, len(rows), batch_size):
        chunk = rows[idx : idx + batch_size]
        dst_db.bulk_save_objects(chunk)
        dst_db.commit()
        inserted += len(chunk)
    return inserted


def seed_postgres(
    target_url: str,
    source_sqlite_path: str,
    batch_size: int = 200,
) -> dict:
    """Create schema on target_url and copy unowned baseline memories & embeddings."""
    normalized_url = _normalize_db_url(target_url)
    if normalized_url.startswith("sqlite"):
        raise ValueError("Target DATABASE_URL must point to PostgreSQL, not SQLite.")
    if not os.path.isfile(source_sqlite_path):
        raise FileNotFoundError(f"Source SQLite database not found: {source_sqlite_path}")

    source_engine = create_engine(
        f"sqlite:///{source_sqlite_path}",
        connect_args={"check_same_thread": False},
    )
    target_engine = create_engine(normalized_url, pool_pre_ping=True)

    Base.metadata.create_all(bind=target_engine, checkfirst=True)

    with Session(source_engine) as src_db, Session(target_engine) as dst_db:
        existing_mem_ids = {row[0] for row in dst_db.query(Memory.id).all()}
        new_memories = [
            Memory(
                id=mem.id,
                memory_type=mem.memory_type,
                content=mem.content,
                embedding=_sanitize_json_value(mem.embedding),
                metadata_=_sanitize_json_value(mem.metadata_),
                is_inferred=mem.is_inferred,
                confidence=mem.confidence,
                created_at=mem.created_at,
                updated_at=mem.updated_at,
            )
            for mem in src_db.query(Memory).all()
            if mem.id not in existing_mem_ids
        ]
        inserted_memories = _bulk_insert_missing(dst_db, new_memories, batch_size)

        existing_emb_ids = {row[0] for row in dst_db.query(MemoryEmbedding.id).all()}
        new_embeddings = [
            MemoryEmbedding(
                id=emb.id,
                memory_id=emb.memory_id,
                model_name=emb.model_name,
                content_hash=emb.content_hash,
                embedding=_sanitize_json_value(emb.embedding),
                dimension=emb.dimension,
                created_at=emb.created_at,
                updated_at=emb.updated_at,
            )
            for emb in src_db.query(MemoryEmbedding).all()
            if emb.id not in existing_emb_ids
        ]
        inserted_embeddings = _bulk_insert_missing(dst_db, new_embeddings, batch_size)

        total_memories = dst_db.query(Memory).count()
        total_embeddings = dst_db.query(MemoryEmbedding).count()

    return {
        "inserted_memories": inserted_memories,
        "inserted_embeddings": inserted_embeddings,
        "total_memories": total_memories,
        "total_embeddings": total_embeddings,
    }


def main() -> None:
    default_sqlite = os.path.join(_REPO_ROOT, "code", "src", "alter_db.sqlite")
    parser = argparse.ArgumentParser(description="Initialize and seed PostgreSQL from alter_db.sqlite.")
    parser.add_argument("--source", default=default_sqlite, help="Path to source SQLite DB.")
    parser.add_argument(
        "--target-url",
        default=os.getenv("DATABASE_URL", ""),
        help="Target PostgreSQL DATABASE_URL (defaults to DATABASE_URL env var).",
    )
    args = parser.parse_args()

    if not args.target_url:
        raise SystemExit("ERROR: Set DATABASE_URL in environment/.env or pass --target-url.")

    result = seed_postgres(args.target_url, args.source)
    print("PostgreSQL initialization & seed complete:")
    for key, value in result.items():
        print(f"  {key}: {value}")


if __name__ == "__main__":
    main()
