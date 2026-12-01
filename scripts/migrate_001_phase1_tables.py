"""
Idempotent Phase 1 database migration script.

Creates only missing Phase 1 tables (`users`, `oauth_tokens`, `feedback`)
while preserving the existing `memories` table schema and all existing records.
"""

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
from code.src.models import Feedback, Memory, OAuthToken, User  # noqa: E402

PHASE1_TABLES = [
    User.__table__,
    OAuthToken.__table__,
    Feedback.__table__,
]


def run_migration(target_engine: Engine = default_engine) -> Dict[str, object]:
    inspector = inspect(target_engine)
    existing_before = set(inspector.get_table_names())

    memories_before = None
    if Memory.__tablename__ in existing_before:
        with target_engine.connect() as conn:
            memories_before = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()

    created_tables: List[str] = []
    skipped_tables: List[str] = []

    for table in PHASE1_TABLES:
        if table.name in existing_before:
            skipped_tables.append(table.name)
        else:
            table.create(bind=target_engine, checkfirst=True)
            created_tables.append(table.name)

    inspector_after = inspect(target_engine)
    existing_after = set(inspector_after.get_table_names())

    memories_after = None
    if Memory.__tablename__ in existing_after:
        with target_engine.connect() as conn:
            memories_after = conn.execute(
                text(f"SELECT COUNT(*) FROM {Memory.__tablename__}")
            ).scalar()

    if memories_before is not None and memories_after != memories_before:
        raise RuntimeError(
            f"Memory count mismatch after migration: before={memories_before}, after={memories_after}"
        )

    return {
        "created_tables": created_tables,
        "skipped_tables": skipped_tables,
        "existing_tables_after": sorted(existing_after),
        "memories_before": memories_before,
        "memories_after": memories_after,
    }


if __name__ == "__main__":
    result = run_migration()
    print("Migration completed safely:")
    print(f"  Created tables : {result['created_tables']}")
    print(f"  Already existed: {result['skipped_tables']}")
    print(f"  All tables     : {result['existing_tables_after']}")
    print(f"  Memories count : {result['memories_after']} (preserved)")
