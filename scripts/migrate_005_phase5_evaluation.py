"""
Idempotent Phase 5 database migration script.

1. Creates a timestamped backup of the target SQLite database before changes.
2. Creates missing `evaluation_runs` table.
3. Safely adds Phase 5 metadata columns to `model_registry`:
   - `dataset_version`, `feature_config`, `limitations`, `is_personalized`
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
    EvaluationRun,
    Memory,
    MemoryEmbedding,
    ModelRegistry,
)
from scripts.migrate_002_phase2_semantic_memory import backup_sqlite_db  # noqa: E402

MODEL_REGISTRY_NEW_COLUMNS = {
    "dataset_version": "VARCHAR",
    "feature_config": "JSON",
    "limitations": "JSON",
    "is_personalized": "BOOLEAN DEFAULT 0",
}


def run_phase5_migration(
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
    if EvaluationRun.__tablename__ in existing_before:
        skipped_tables.append(EvaluationRun.__tablename__)
    else:
        EvaluationRun.__table__.create(bind=target_engine, checkfirst=True)
        created_tables.append(EvaluationRun.__tablename__)

    added_registry_columns: List[str] = []
    if ModelRegistry.__tablename__ in existing_before:
        cols = {c["name"] for c in inspector.get_columns(ModelRegistry.__tablename__)}
        with target_engine.begin() as conn:
            for col_name, col_ddl in MODEL_REGISTRY_NEW_COLUMNS.items():
                if col_name not in cols:
                    conn.execute(
                        text(
                            f"ALTER TABLE {ModelRegistry.__tablename__} ADD COLUMN {col_name} {col_ddl}"
                        )
                    )
                    added_registry_columns.append(col_name)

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
            f"Memory count mismatch after Phase 5 migration: {memories_before} != {memories_after}"
        )
    if embeddings_before is not None and embeddings_after != embeddings_before:
        raise RuntimeError(
            f"MemoryEmbedding count mismatch after Phase 5 migration: {embeddings_before} != {embeddings_after}"
        )

    return {
        "backup_path": backup_path,
        "created_tables": created_tables,
        "skipped_tables": skipped_tables,
        "added_registry_columns": added_registry_columns,
        "existing_tables_after": sorted(existing_after),
        "memories_count": memories_after,
        "embeddings_count": embeddings_after,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Phase 5 ML evaluation migration.")
    parser.add_argument("--no-backup", action="store_true", help="Skip creating SQLite backup.")
    args = parser.parse_args()

    result = run_phase5_migration(create_backup=not args.no_backup)
    print("Phase 5 migration completed safely:")
    print(f"  Backup created        : {result['backup_path']}")
    print(f"  Created tables        : {result['created_tables']}")
    print(f"  Skipped tables        : {result['skipped_tables']}")
    print(f"  Added registry columns: {result['added_registry_columns']}")
    print(f"  Memories count        : {result['memories_count']} (preserved)")
    print(f"  Embeddings count      : {result['embeddings_count']} (preserved)")
