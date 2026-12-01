from typing import Any, Dict, List, Optional
from sqlalchemy import or_
from sqlalchemy.orm import Session

if __package__:
    from .embeddings import (
        compute_content_hash,
        cosine_similarity,
        encode_query,
        encode_texts,
        get_active_model_name,
    )
    from .models import Memory, MemoryEmbedding, MemoryOwnership, MemoryType
else:
    from embeddings import (
        compute_content_hash,
        cosine_similarity,
        encode_query,
        encode_texts,
        get_active_model_name,
    )
    from models import Memory, MemoryEmbedding, MemoryOwnership, MemoryType


def get_accessible_memories(
    db: Session,
    user_id: Optional[str] = None,
    memory_type: Optional[MemoryType] = None,
) -> List[Memory]:
    """
    Return shared baseline memories (unowned in memory_ownership) plus,
    when user_id is supplied, ONLY that user's private memories.
    """
    query = db.query(Memory).outerjoin(
        MemoryOwnership, Memory.id == MemoryOwnership.memory_id
    )
    if user_id:
        query = query.filter(
            or_(
                MemoryOwnership.user_id.is_(None),
                MemoryOwnership.user_id == user_id,
            )
        )
    else:
        query = query.filter(MemoryOwnership.user_id.is_(None))

    if memory_type is not None:
        query = query.filter(Memory.memory_type == memory_type)

    return query.all()


def create_user_memory(
    db: Session,
    user_id: str,
    memory_type: MemoryType,
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
    is_inferred: bool = False,
    confidence: float = 1.0,
) -> Memory:
    """Create a private memory owned strictly by `user_id`."""
    mem = Memory(
        memory_type=memory_type,
        content=content,
        metadata_=metadata or {},
        is_inferred=is_inferred,
        confidence=confidence,
    )
    db.add(mem)
    db.flush()

    ownership = MemoryOwnership(memory_id=mem.id, user_id=user_id)
    db.add(ownership)

    vecs, model_name, fallback_used = encode_texts([content])
    if not fallback_used and vecs:
        c_hash = compute_content_hash(content)
        db.add(
            MemoryEmbedding(
                memory_id=mem.id,
                model_name=model_name,
                content_hash=c_hash,
                embedding=vecs[0],
                dimension=len(vecs[0]),
            )
        )

    db.commit()
    db.refresh(mem)
    return mem


def _load_or_encode_memories(
    db: Session,
    memories: List[Memory],
    persist_missing: bool = True,
) -> tuple[Dict[str, List[float]], str, bool]:
    if not memories:
        model_name, fallback_used = get_active_model_name()
        return {}, model_name, fallback_used

    active_model, fallback_used = get_active_model_name()
    vectors_by_id: Dict[str, List[float]] = {}
    missing_memories: List[tuple[Memory, str]] = []

    if not fallback_used:
        mem_ids = [m.id for m in memories]
        existing_rows = (
            db.query(MemoryEmbedding)
            .filter(
                MemoryEmbedding.model_name == active_model,
                MemoryEmbedding.memory_id.in_(mem_ids),
            )
            .all()
        )
        existing_map = {r.memory_id: r for r in existing_rows}
        hash_map = {r.content_hash: r.embedding for r in existing_rows}

        for m in memories:
            c_hash = compute_content_hash(m.content)
            row = existing_map.get(m.id)
            if row is not None and row.content_hash == c_hash:
                vectors_by_id[m.id] = row.embedding
            elif c_hash in hash_map:
                vectors_by_id[m.id] = hash_map[c_hash]
                if persist_missing:
                    if row is not None:
                        row.content_hash = c_hash
                        row.embedding = hash_map[c_hash]
                        row.dimension = len(hash_map[c_hash])
                    else:
                        db.add(
                            MemoryEmbedding(
                                memory_id=m.id,
                                model_name=active_model,
                                content_hash=c_hash,
                                embedding=hash_map[c_hash],
                                dimension=len(hash_map[c_hash]),
                            )
                        )
            else:
                missing_memories.append((m, c_hash))
    else:
        missing_memories = [(m, compute_content_hash(m.content)) for m in memories]

    if missing_memories:
        encoded_vecs, used_model, used_fallback = encode_texts(
            [m.content for m, _ in missing_memories]
        )
        active_model = used_model
        fallback_used = used_fallback

        for (m, c_hash), vec in zip(missing_memories, encoded_vecs):
            vectors_by_id[m.id] = vec
            if persist_missing and not used_fallback:
                existing_row = (
                    db.query(MemoryEmbedding)
                    .filter(
                        MemoryEmbedding.memory_id == m.id,
                        MemoryEmbedding.model_name == used_model,
                    )
                    .first()
                )
                if existing_row is not None:
                    existing_row.content_hash = c_hash
                    existing_row.embedding = vec
                    existing_row.dimension = len(vec)
                else:
                    db.add(
                        MemoryEmbedding(
                            memory_id=m.id,
                            model_name=used_model,
                            content_hash=c_hash,
                            embedding=vec,
                            dimension=len(vec),
                        )
                    )

        if persist_missing and not used_fallback:
            try:
                db.commit()
            except Exception:
                db.rollback()

    return vectors_by_id, active_model, fallback_used


def retrieve_semantic_memories(
    query: str,
    db: Session,
    user_id: Optional[str] = None,
    memory_type: Optional[MemoryType] = None,
    limit: int = 5,
    persist_missing: bool = True,
) -> Dict[str, Any]:
    cleaned_query = (query or "").strip()
    clamped_limit = max(1, min(int(limit or 5), 100))

    if not cleaned_query:
        model_name, fallback_used = get_active_model_name()
        return {
            "query": "",
            "results": [],
            "count": 0,
            "model_name": model_name,
            "fallback_used": fallback_used,
            "status": "empty_query",
        }

    memories = get_accessible_memories(db, user_id=user_id, memory_type=memory_type)
    if not memories:
        model_name, fallback_used = get_active_model_name()
        return {
            "query": cleaned_query,
            "results": [],
            "count": 0,
            "model_name": model_name,
            "fallback_used": fallback_used,
            "status": "no_memories",
        }

    query_vec, model_name, fallback_used = encode_query(cleaned_query)
    mem_vectors, vec_model_name, vec_fallback = _load_or_encode_memories(
        db, memories, persist_missing=persist_missing
    )

    scored = []
    for m in memories:
        m_vec = mem_vectors.get(m.id)
        sim = cosine_similarity(query_vec, m_vec) if m_vec else 0.0
        mem_conf = float(m.confidence) if m.confidence is not None else 1.0
        # Slight boost for verified (non-inferred) and higher-confidence facts as tie-breaker
        ranking_score = sim + (0.015 * mem_conf) + (0.01 if not m.is_inferred else 0.0)
        scored.append((ranking_score, sim, m))

    scored.sort(key=lambda item: item[0], reverse=True)
    top_items = scored[:clamped_limit]

    results = [
        {
            "memory": m,
            "similarity_score": round(sim, 4),
            "ranking_score": round(rank_score, 4),
        }
        for rank_score, sim, m in top_items
    ]

    return {
        "query": cleaned_query,
        "results": results,
        "count": len(results),
        "model_name": vec_model_name or model_name,
        "fallback_used": fallback_used or vec_fallback,
        "status": "ok",
    }
