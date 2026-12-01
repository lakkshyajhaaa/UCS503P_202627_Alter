"""
Idempotent Phase 2 database migration script.

1. Creates a timestamped backup of the target SQLite file before modifying anything.
2. Creates only missing Phase 2 tables (`memory_embeddings`, `memory_ownership`, `simulation_logs`).
3. Preserves the original `memories` schema and all 671 memory records untouched.
4. Optionally runs safe embedding backfill if `--backfill` is passed.
"""

import argparse
from datetime import datetime
import os
import shutil
import sys
from typing import Dict, List, Optional
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from code.src.database import SessionLocal, engine as default_engine  # noqa: E402
from code.src.embeddings import backfill_memory_embeddings  # noqa: E402
from code.src.models import (  # noqa: E402
    Memory,
    MemoryEmbedding,
    MemoryOwnership,
    SimulationLog,
)

PHASE2_TABLES = [
    MemoryEmbedding.__table__,
    MemoryOwnership.__table__,
    SimulationLog.__table__,
]


def backup_sqlite_db(target_engine: Engine, backup_dir: Optional[str] = None) -> Optional[str]:
    url_str = str(target_engine.url)
    if not url_str.startswith("sqlite:///"):
        return None
    db_file = url_str.replace("sqlite:///", "", 1)
    if not db_file or db_file == ":memory:" or not os.path.exists(db_file):
        return None

    dest_dir = backup_dir or os.path.join(os.path.dirname(db_file), "backups")
    os.makedirs(dest_dir, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.basename(db_file)
    backup_path = os.path.join(dest_dir, f"{base}.{ts}.bak")
    shutil.copy2(db_file, backup_path)
    return backup_path


def run_phase2_migration(
    target_engine: Engine = default_engine,
    create_backup: bool = True,
    backup_dir: Optional[str] = None,
) -> Dict[str, object]:
    backup_path = backup_sqlite_db(target_engine, backup_dir=backup_dir) if create_backup else None

    inspector = inspect(target_engine)
    existing_before = set(inspector.get_table_names())

    memories_before = None
    sample_before = None
    if Memory.__tablename__ in existing_before:
        with target_engine.connect() as conn:
            memories_before = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()
            sample_before = conn.execute(
                text(f"SELECT id, memory_type, content FROM {Memory.__tablename__} ORDER BY id LIMIT 3")
            ).fetchall()

    created_tables: List[str] = []
    skipped_tables: List[str] = []

    for table in PHASE2_TABLES:
        if table.name in existing_before:
            skipped_tables.append(table.name)
        else:
            table.create(bind=target_engine, checkfirst=True)
            created_tables.append(table.name)

    inspector_after = inspect(target_engine)
    existing_after = set(inspector_after.get_table_names())

    memories_after = None
    sample_after = None
    if Memory.__tablename__ in existing_after:
        with target_engine.connect() as conn:
            memories_after = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()
            sample_after = conn.execute(
                text(f"SELECT id, memory_type, content FROM {Memory.__tablename__} ORDER BY id LIMIT 3")
            ).fetchall()

    if memories_before is not None and memories_after != memories_before:
        raise RuntimeError(
            f"Memory count mismatch after Phase 2 migration: before={memories_before}, after={memories_after}"
        )
    if sample_before != sample_after:
        raise RuntimeError("Sample memory records changed during migration!")

    return {
        "backup_path": backup_path,
        "created_tables": created_tables,
        "skipped_tables": skipped_tables,
        "existing_tables_after": sorted(existing_after),
        "memories_before": memories_before,
        "memories_after": memories_after,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Phase 2 semantic memory DB migration.")
    parser.add_argument("--backfill", action="store_true", help="Run Sentence-Transformer embedding backfill after migration.")
    parser.add_argument("--no-backup", action="store_true", help="Skip creating SQLite backup file.")
    args = parser.parse_args()

    result = run_phase2_migration(create_backup=not args.no_backup)
    print("Phase 2 migration completed safely:")
    print(f"  Backup created : {result['backup_path']}")
    print(f"  Created tables : {result['created_tables']}")
    print(f"  Already existed: {result['skipped_tables']}")
    print(f"  All tables     : {result['existing_tables_after']}")
    print(f"  Memories count : {result['memories_after']} (preserved)")

    if args.backfill:
        db = SessionLocal()
        try:
            bf = backfill_memory_embeddings(db)
            print("Embedding backfill result:", bf)
        finally:
            db.close()
