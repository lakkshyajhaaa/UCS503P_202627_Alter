import math
from code.src.embeddings import (
    backfill_memory_embeddings,
    clear_embedding_cache,
    cosine_similarity,
    encode_query,
    encode_texts,
    get_embedding_status,
    reset_embedding_state,
    set_custom_encoder,
)
from code.src.models import Memory, MemoryEmbedding, MemoryType
from code.src.retrieval import create_user_memory


def _semantic_mock_encoder(texts):
    """
    Deterministic semantic concept-space mock encoder (no model download needed).
    Produces high similarity for synonyms/paraphrases sharing meaning even with different words.
    Dimensions: [evening_social, study_academic, morning_routine, workload_pressure, leisure]
    """
    concept_terms = [
        {"evening", "dinner", "party", "invitation", "supper", "banquet", "night", "social", "outing", "rest", "recovery", "late"},
        {"study", "exam", "coursework", "academic", "class", "revision", "os", "dbms", "learn", "lecture", "research", "homework", "university"},
        {"morning", "breakfast", "wake", "exercise", "workout", "gym", "jog", "fitness", "early", "routine"},
        {"freelance", "workload", "overtime", "project", "busy", "client", "extra", "deadline", "overcommitment"},
        {"game", "gaming", "movie", "leisure", "break", "relax", "cinema", "film", "chill"},
    ]
    out = []
    for text in texts:
        words = set((text or "").lower().replace(",", " ").replace(".", " ").replace("?", " ").split())
        vec = [0.05] * 5
        for idx, terms in enumerate(concept_terms):
            overlap = len(words & terms)
            if overlap:
                vec[idx] += float(overlap)
        norm = math.sqrt(sum(x * x for x in vec))
        out.append([x / norm for x in vec])
    return out


def _register_user(client, email: str):
    res = client.post(
        "/api/register",
        json={"email": email, "password": "password123"},
    )
    assert res.status_code == 201
    return res.json()


def test_embedding_generation_and_semantic_similarity_with_synonyms():
    set_custom_encoder(_semantic_mock_encoder, model_name="mock-MiniLM-L6-v2")
    # Different words ("supper banquet invitation" vs "evening dinner outing")
    vecs, model_name, fallback_used = encode_texts(
        [
            "Should I attend the supper banquet invitation?",
            "Evening dinner outing with friends",
            "Morning jog and gym fitness workout",
        ]
    )
    assert model_name == "mock-MiniLM-L6-v2"
    assert fallback_used is False
    assert len(vecs) == 3

    sim_related = cosine_similarity(vecs[0], vecs[1])
    sim_unrelated = cosine_similarity(vecs[0], vecs[2])
    assert sim_related > 0.85
    assert sim_related > sim_unrelated


def test_embedding_deduplication_and_cache(monkeypatch):
    calls = {"count": 0}

    def counting_encoder(texts):
        calls["count"] += len(texts)
        return _semantic_mock_encoder(texts)

    set_custom_encoder(counting_encoder, model_name="mock-cache-model")
    clear_embedding_cache()

    # Duplicate inputs in same batch should only encode once
    encode_texts(["Study OS lecture", "Study OS lecture", "Study  OS  lecture"])
    assert calls["count"] == 1

    # Subsequent call hits TTL cache
    encode_query("Study OS lecture")
    assert calls["count"] == 1


def test_missing_model_graceful_fallback(client, monkeypatch):
    reset_embedding_state(clear_custom=True)

    # Simulate sentence_transformers import failure / missing model
    monkeypatch.setattr(
        "code.src.embeddings._load_sentence_transformer",
        lambda: None,
    )

    vec, model_name, fallback_used = encode_query("Should I study for my exam?")
    assert fallback_used is True
    assert len(vec) == 384
    assert any(v != 0.0 for v in vec)

    status = get_embedding_status()
    assert status["configured_model"]

    # Existing API endpoints remain completely usable when model is unavailable
    sim_res = client.post(
        "/api/simulate",
        json={"scenario": "Should I prepare for my academic exam tonight?"},
    )
    assert sim_res.status_code == 200
    body = sim_res.json()
    assert body["fallback_used"] is True
    assert "prediction" in body
    assert "confidence" in body
    assert "explanation" in body


def test_semantic_memory_retrieval_and_empty_query_safety(client):
    set_custom_encoder(_semantic_mock_encoder, model_name="mock-MiniLM-L6-v2")

    res = client.get("/api/memories/search?q=university%20lecture%20homework&limit=5")
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 5
    assert data["fallback_used"] is False
    scores = [item["similarity_score"] for item in data["results"]]
    assert scores == sorted(scores, reverse=True)
    # Top semantic matches for academic/study query should relate to classes/study
    top_text = " ".join(item["content"].lower() for item in data["results"])
    assert any(k in top_text for k in ["class", "study", "academic", "os", "dbms"])

    empty_res = client.get("/api/memories/search?q=%20%20%20")
    assert empty_res.status_code == 200
    assert empty_res.json()["status"] == "empty_query"
    assert empty_res.json()["results"] == []


def test_user_private_memory_isolation(client, db_session):
    set_custom_encoder(_semantic_mock_encoder, model_name="mock-MiniLM-L6-v2")
    user_a = _register_user(client, "mema@example.com")
    user_b = _register_user(client, "memb@example.com")

    create_user_memory(
        db_session,
        user_id=user_a["user_id"],
        memory_type=MemoryType.SEMANTIC,
        content="Private User A rule: never accept extra freelance client deadlines during exams.",
        is_inferred=False,
        confidence=1.0,
    )

    res_a = client.get(
        "/api/memories/search?q=freelance%20client%20deadline&limit=10",
        headers={"Authorization": f"Bearer {user_a['access_token']}"},
    )
    assert res_a.status_code == 200
    contents_a = [r["content"] for r in res_a.json()["results"]]
    assert any("Private User A rule" in c for c in contents_a)

    res_b = client.get(
        "/api/memories/search?q=freelance%20client%20deadline&limit=10",
        headers={"Authorization": f"Bearer {user_b['access_token']}"},
    )
    assert res_b.status_code == 200
    contents_b = [r["content"] for r in res_b.json()["results"]]
    assert not any("Private User A rule" in c for c in contents_b)

    res_anon = client.get("/api/memories/semantic?limit=50")
    assert res_anon.status_code == 200
    assert not any("Private User A rule" in m["content"] for m in res_anon.json())


def test_feedback_integration_and_isolation_in_prediction(client):
    set_custom_encoder(_semantic_mock_encoder, model_name="mock-MiniLM-L6-v2")
    user_a = _register_user(client, "fba@example.com")
    user_b = _register_user(client, "fbb@example.com")
    headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    fb_res = client.post(
        "/api/feedback",
        headers=headers_a,
        json={
            "scenario": "Attending a late dinner invitation with colleagues",
            "prediction": "Decline evening invitation",
            "chosen_action": "Accepted dinner for networking",
            "reason": "Important career meetup",
            "outcome": "Valuable connections made",
            "correct": False,
        },
    )
    assert fb_res.status_code == 201

    sim_a = client.post(
        "/api/simulate",
        headers=headers_a,
        json={
            "scenario": "Should I go to a supper banquet invitation tonight?",
            "context": {"energy_level": "high"},
        },
    )
    assert sim_a.status_code == 200
    data_a = sim_a.json()
    assert "Accepted dinner for networking" in data_a["prediction"]
    assert data_a["feedback_summary"]["negative_count"] == 1
    assert data_a["confidence_breakdown"]["calibration_note"]
    assert len(data_a["contextual_factors"]) >= 2
    assert "similarity" in data_a["reasoning"][0]

    # User B must NOT receive User A's feedback override
    sim_b = client.post(
        "/api/simulate",
        headers=headers_b,
        json={"scenario": "Should I go to a supper banquet invitation tonight?"},
    )
    assert sim_b.status_code == 200
    data_b = sim_b.json()
    assert "Accepted dinner for networking" not in data_b["prediction"]
    assert data_b["feedback_summary"]["relevant_count"] == 0


def test_safe_backfill_preserves_671_memories_and_skips_duplicates(db_session):
    set_custom_encoder(_semantic_mock_encoder, model_name="mock-backfill-v1")
    assert db_session.query(Memory).count() == 671

    first = backfill_memory_embeddings(db_session, batch_size=128)
    assert first["status"] == "completed"
    assert first["total_memories"] == 671
    assert db_session.query(Memory).count() == 671
    assert (
        db_session.query(MemoryEmbedding)
        .filter(MemoryEmbedding.model_name == "mock-backfill-v1")
        .count()
        == 671
    )

    # Second run skips all 671 already up-to-date embeddings
    second = backfill_memory_embeddings(db_session, batch_size=128)
    assert second["status"] == "completed"
    assert second["encoded_new"] == 0
    assert second["skipped_up_to_date"] == 671
