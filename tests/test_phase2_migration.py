import os
import shutil
import sqlite3
from sqlalchemy import create_engine, inspect
from scripts.migrate_001_phase1_tables import run_migration
from scripts.migrate_002_phase2_semantic_memory import run_phase2_migration


def test_phase2_migration_creates_backup_is_idempotent_and_preserves_671_memories(
    tmp_path, prod_db_path
):
    temp_db = tmp_path / "phase2_mig_test.sqlite"
    backup_dir = tmp_path / "backups"
    shutil.copyfile(prod_db_path, temp_db)

    conn = sqlite3.connect(temp_db)
    before_cols = [
        row[1] for row in conn.execute("PRAGMA table_info(memories)").fetchall()
    ]
    before_count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    before_samples = conn.execute(
        "SELECT id, memory_type, content FROM memories ORDER BY id LIMIT 5"
    ).fetchall()
    conn.close()
    assert before_count == 671

    test_engine = create_engine(
        f"sqlite:///{temp_db}", connect_args={"check_same_thread": False}
    )
    run_migration(target_engine=test_engine)

    first = run_phase2_migration(
        target_engine=test_engine,
        create_backup=True,
        backup_dir=str(backup_dir),
    )
    assert first["backup_path"] is not None
    assert os.path.exists(first["backup_path"])
    assert first["memories_before"] == 671
    assert first["memories_after"] == 671
    assert {"memory_embeddings", "memory_ownership", "simulation_logs"}.issubset(
        set(first["existing_tables_after"])
    )

    # Idempotent second run
    second = run_phase2_migration(
        target_engine=test_engine,
        create_backup=False,
    )
    assert second["created_tables"] == []
    assert set(second["skipped_tables"]) == {
        "memory_embeddings",
        "memory_ownership",
        "simulation_logs",
    }
    assert second["memories_after"] == 671

    inspector = inspect(test_engine)
    assert [c["name"] for c in inspector.get_columns("memories")] == before_cols

    conn2 = sqlite3.connect(temp_db)
    after_samples = conn2.execute(
        "SELECT id, memory_type, content FROM memories ORDER BY id LIMIT 5"
    ).fetchall()
    conn2.close()
    assert after_samples == before_samples
