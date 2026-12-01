import shutil
import sqlite3
from sqlalchemy import create_engine, inspect
from scripts.migrate_001_phase1_tables import run_migration


def test_migration_is_idempotent_and_preserves_671_memories(tmp_path, prod_db_path):
    temp_db = tmp_path / "migration_test.sqlite"
    shutil.copyfile(prod_db_path, temp_db)

    conn = sqlite3.connect(temp_db)
    before_cols = [
        row[1] for row in conn.execute("PRAGMA table_info(memories)").fetchall()
    ]
    before_count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    conn.close()
    assert before_count == 671

    test_engine = create_engine(
        f"sqlite:///{temp_db}", connect_args={"check_same_thread": False}
    )

    first_run = run_migration(target_engine=test_engine)
    assert first_run["memories_before"] == 671
    assert first_run["memories_after"] == 671
    assert {"users", "oauth_tokens", "feedback"}.issubset(
        set(first_run["existing_tables_after"])
    )

    # Execute a second time to verify idempotency
    second_run = run_migration(target_engine=test_engine)
    assert second_run["created_tables"] == []
    assert set(second_run["skipped_tables"]) == {"users", "oauth_tokens", "feedback"}
    assert second_run["memories_after"] == 671

    inspector = inspect(test_engine)
    after_cols = [col["name"] for col in inspector.get_columns("memories")]
    assert after_cols == before_cols


def test_existing_endpoints_and_frontend_preserved(client):
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["status"] == "online"

    api_root = client.get("/api")
    assert api_root.status_code == 200

    overview = client.get("/api/overview")
    assert overview.status_code == 200
    assert overview.json()["metrics"]["total_memories"] == 671

    memories = client.get("/api/memories/episodic?limit=5")
    assert memories.status_code == 200
    assert len(memories.json()) == 5

    sim = client.post(
        "/api/simulate",
        json={"scenario": "Should I attend a Thursday dinner party?"},
    )
    assert sim.status_code == 200
    sim_json = sim.json()
    assert "prediction" in sim_json
    assert "confidence" in sim_json
    assert len(sim_json["reasoning"]) == 5

    account_page = client.get("/app/settings/account/index.html")
    assert account_page.status_code == 200
    assert "Connect Google Calendar" in account_page.text
    assert "Sync Now" in account_page.text
    assert "Disconnect" in account_page.text
