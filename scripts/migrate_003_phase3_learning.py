"""
Idempotent Phase 3 database migration script.

1. Creates a timestamped backup of the target SQLite database before changes.
2. Creates missing Phase 3 tables:
   - `user_profiles`
   - `user_preferences`
   - `prediction_records`
   - `model_registry`
3. Safely adds missing nullable/defaulted columns on `feedback`:
   - `prediction_id`, `dedup_hash`, `weight`
4. Verifies all 671 original `memories` and `memory_embeddings` remain intact.
"""

import argparse
import os
import sys
from typing import Dict, List
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from code.src.database import engine as default_engine  # noqa: E402
from code.src.models import (  # noqa: E402
    Feedback,
    Memory,
    MemoryEmbedding,
    ModelRegistry,
    PredictionRecord,
    UserPreference,
    UserProfile,
)
from scripts.migrate_002_phase2_semantic_memory import backup_sqlite_db  # noqa: E402

PHASE3_TABLES = [
    UserProfile.__table__,
    UserPreference.__table__,
    PredictionRecord.__table__,
    ModelRegistry.__table__,
]

FEEDBACK_NEW_COLUMNS = {
    "prediction_id": "VARCHAR",
    "dedup_hash": "VARCHAR",
    "weight": "FLOAT DEFAULT 1.0",
}


def run_phase3_migration(
    target_engine: Engine = default_engine,
    create_backup: bool = True,
    backup_dir: str | None = None,
) -> Dict[str, object]:
    backup_path = (
        backup_sqlite_db(target_engine, backup_dir=backup_dir)
        if create_backup
        else None
    )

    inspector = inspect(target_engine)
    existing_before = set(inspector.get_table_names())

    memories_before = None
    embeddings_before = None
    if Memory.__tablename__ in existing_before:
        with target_engine.connect() as conn:
            memories_before = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()
    if MemoryEmbedding.__tablename__ in existing_before:
        with target_engine.connect() as conn:
            embeddings_before = conn.execute(
                text(f"SELECT COUNT(*) FROM {MemoryEmbedding.__tablename__}")
            ).scalar()

    created_tables: List[str] = []
    skipped_tables: List[str] = []
    for table in PHASE3_TABLES:
        if table.name in existing_before:
            skipped_tables.append(table.name)
        else:
            table.create(bind=target_engine, checkfirst=True)
            created_tables.append(table.name)

    added_feedback_columns: List[str] = []
    if Feedback.__tablename__ in existing_before:
        fb_cols = {c["name"] for c in inspector.get_columns(Feedback.__tablename__)}
        with target_engine.begin() as conn:
            for col_name, col_ddl in FEEDBACK_NEW_COLUMNS.items():
                if col_name not in fb_cols:
                    conn.execute(
                        text(
                            f"ALTER TABLE {Feedback.__tablename__} ADD COLUMN {col_name} {col_ddl}"
                        )
                    )
                    added_feedback_columns.append(col_name)

    inspector_after = inspect(target_engine)
    existing_after = set(inspector_after.get_table_names())

    memories_after = None
    embeddings_after = None
    if Memory.__tablename__ in existing_after:
        with target_engine.connect() as conn:
            memories_after = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()
    if MemoryEmbedding.__tablename__ in existing_after:
        with target_engine.connect() as conn:
            embeddings_after = conn.execute(
                text(f"SELECT COUNT(*) FROM {MemoryEmbedding.__tablename__}")
            ).scalar()

    if memories_before is not None and memories_after != memories_before:
        raise RuntimeError(
            f"Memory count mismatch after Phase 3 migration: {memories_before} != {memories_after}"
        )
    if embeddings_before is not None and embeddings_after != embeddings_before:
        raise RuntimeError(
            f"MemoryEmbedding count mismatch after Phase 3 migration: {embeddings_before} != {embeddings_after}"
        )

    return {
        "backup_path": backup_path,
        "created_tables": created_tables,
        "skipped_tables": skipped_tables,
        "added_feedback_columns": added_feedback_columns,
        "existing_tables_after": sorted(existing_after),
        "memories_count": memories_after,
        "embeddings_count": embeddings_after,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Phase 3 learning & profiling migration.")
    parser.add_argument("--no-backup", action="store_true", help="Skip creating SQLite backup.")
    args = parser.parse_args()

    result = run_phase3_migration(create_backup=not args.no_backup)
    print("Phase 3 migration completed safely:")
    print(f"  Backup created        : {result['backup_path']}")
    print(f"  Created tables        : {result['created_tables']}")
    print(f"  Skipped tables        : {result['skipped_tables']}")
    print(f"  Added feedback columns: {result['added_feedback_columns']}")
    print(f"  Memories count        : {result['memories_count']} (preserved)")
    print(f"  Embeddings count      : {result['embeddings_count']} (preserved)")
