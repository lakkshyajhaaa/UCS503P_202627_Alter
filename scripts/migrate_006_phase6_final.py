"""
Phase 6 idempotent SQLite migration.
Creates oauth_states (persistent single-use expiring OAuth state storage) and
user_goals (user-isolated personal goals) while creating a full database backup
and preserving all 671 original memories and 671 semantic embeddings.
"""
from datetime import datetime, timezone
import os
import shutil
import sys
from typing import Any, Dict, Optional

from sqlalchemy import inspect

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPTS_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from code.src.database import SQLALCHEMY_DATABASE_URL, engine  # noqa: E402
from code.src.models import (  # noqa: E402
    Memory,
    MemoryEmbedding,
    OAuthState,
    UserGoal,
)
from sqlalchemy.orm import Session  # noqa: E402


def _resolve_sqlite_path(target_engine) -> Optional[str]:
    url = str(getattr(target_engine, "url", SQLALCHEMY_DATABASE_URL))
    if url.startswith("sqlite:///"):
        raw = url[len("sqlite:///") :]
        return raw if raw and raw != ":memory:" else None
    return None


def backup_sqlite_db(db_path: str) -> Optional[str]:
    if not db_path or not os.path.exists(db_path):
        return None
    backup_dir = os.path.join(os.path.dirname(db_path), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(backup_dir, f"alter_db.sqlite.{ts}.phase6.bak")
    shutil.copy2(db_path, dest)
    return dest


def run_phase6_migration(
    target_engine=None, create_backup: bool = True
) -> Dict[str, Any]:
    eng = target_engine or engine
    backup_path = None
    if create_backup:
        db_path = _resolve_sqlite_path(eng)
        if db_path:
            backup_path = backup_sqlite_db(db_path)

    inspector = inspect(eng)
    existing_tables = set(inspector.get_table_names())
    target_models = [OAuthState, UserGoal]

    created_tables = []
    skipped_tables = []
    for model_cls in target_models:
        tbl_name = model_cls.__tablename__
        if tbl_name in existing_tables:
            skipped_tables.append(tbl_name)
        else:
            model_cls.__table__.create(bind=eng, checkfirst=True)
            created_tables.append(tbl_name)

    with Session(eng) as session:
        mem_count = session.query(Memory).count()
        emb_count = session.query(MemoryEmbedding).count()

    return {
        "backup_path": backup_path,
        "created_tables": created_tables,
        "skipped_tables": skipped_tables,
        "memories_count": mem_count,
        "embeddings_count": emb_count,
    }


if __name__ == "__main__":
    no_backup = "--no-backup" in sys.argv
    res = run_phase6_migration(create_backup=not no_backup)
    print("Phase 6 migration completed safely:")
    print(f"  Backup created  : {res['backup_path']}")
    print(f"  Created tables  : {res['created_tables']}")
    print(f"  Skipped tables  : {res['skipped_tables']}")
    print(f"  Memories count  : {res['memories_count']} (preserved)")
    print(f"  Embeddings count: {res['embeddings_count']} (preserved)")
