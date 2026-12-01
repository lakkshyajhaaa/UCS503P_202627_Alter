import hashlib
import inspect
import logging
import math
from threading import Lock
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from cachetools import TTLCache
from sqlalchemy.orm import Session

if __package__:
    from .config import (
        EMBEDDING_DEVICE,
        EMBEDDING_DIMENSION,
        EMBEDDING_LOCAL_ONLY,
        EMBEDDING_MODEL_NAME,
    )
    from .models import Memory, MemoryEmbedding
else:
    from config import (
        EMBEDDING_DEVICE,
        EMBEDDING_DIMENSION,
        EMBEDDING_LOCAL_ONLY,
        EMBEDDING_MODEL_NAME,
    )
    from models import Memory, MemoryEmbedding

logger = logging.getLogger(__name__)

FALLBACK_MODEL_NAME = "fallback-feature-hash-v1"

_model_lock = Lock()
_cache_lock = Lock()
_model_instance: Any = None
_model_attempted: bool = False
_model_error: Optional[str] = None
_custom_encoder: Optional[Callable[[List[str]], List[List[float]]]] = None
_custom_model_name: Optional[str] = None

# Cache up to 2048 text embeddings for 1 hour to avoid recomputing repeated queries
_text_embedding_cache: TTLCache = TTLCache(maxsize=2048, ttl=3600)


def compute_content_hash(text: str) -> str:
    normalized = " ".join((text or "").strip().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _normalize_vector(vec: Sequence[float]) -> List[float]:
    values = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in values))
    if norm <= 0.0:
        return [0.0 for _ in values]
    return [x / norm for x in values]


def _fallback_encode(text: str, dim: int = EMBEDDING_DIMENSION) -> List[float]:
    """
    Deterministic offline fallback encoder used ONLY when Sentence-Transformers
    is unavailable or model download fails. Keeps the app functional offline.
    """
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return [0.0] * dim
    for ch in ",.!?;:'\"()[]{}":
        cleaned = cleaned.replace(ch, " ")
    words = cleaned.split()
    if not words:
        return [0.0] * dim
    vec = [0.0] * dim
    for w in words:
        h = int(hashlib.sha256(w.encode("utf-8")).hexdigest(), 16)
        vec[h % dim] += 1.0 + math.log(1.0 + len(w))
    return _normalize_vector(vec)


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        norm_a += fa * fa
        norm_b += fb * fb
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    sim = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    return max(-1.0, min(1.0, sim))


def set_custom_encoder(
    encoder_fn: Optional[Callable[[List[str]], List[List[float]]]],
    model_name: Optional[str] = None,
) -> None:
    """Test helper to inject a deterministic semantic encoder without downloading models."""
    global _custom_encoder, _custom_model_name
    with _model_lock:
        _custom_encoder = encoder_fn
        _custom_model_name = model_name or EMBEDDING_MODEL_NAME
    clear_embedding_cache()


def reset_embedding_state(clear_custom: bool = True) -> None:
    global _model_instance, _model_attempted, _model_error, _custom_encoder, _custom_model_name
    with _model_lock:
        _model_instance = None
        _model_attempted = False
        _model_error = None
        if clear_custom:
            _custom_encoder = None
            _custom_model_name = None
    clear_embedding_cache()


def clear_embedding_cache() -> None:
    with _cache_lock:
        _text_embedding_cache.clear()


def _instantiate_sentence_transformer(local_only: bool) -> Any:
    import os
    from sentence_transformers import SentenceTransformer

    model_target = EMBEDDING_MODEL_NAME
    if local_only:
        if os.path.isdir(EMBEDDING_MODEL_NAME):
            model_target = EMBEDDING_MODEL_NAME
        else:
            from huggingface_hub import snapshot_download

            model_target = snapshot_download(
                repo_id=EMBEDDING_MODEL_NAME,
                local_files_only=True,
            )

    kwargs: Dict[str, Any] = {"device": EMBEDDING_DEVICE}
    sig = inspect.signature(SentenceTransformer.__init__)
    if "local_files_only" in sig.parameters:
        kwargs["local_files_only"] = local_only

    return SentenceTransformer(model_target, **kwargs)


def _load_sentence_transformer() -> Any:
    global _model_instance, _model_attempted, _model_error
    if _model_instance is not None:
        return _model_instance
    with _model_lock:
        if _model_instance is not None:
            return _model_instance
        if _model_attempted and _model_instance is None:
            return None
        _model_attempted = True
        try:
            # Always try local HuggingFace cache first so cached models load instantly offline
            try:
                _model_instance = _instantiate_sentence_transformer(local_only=True)
                _model_error = None
                return _model_instance
            except Exception as local_exc:
                if EMBEDDING_LOCAL_ONLY:
                    raise local_exc
                _model_instance = _instantiate_sentence_transformer(local_only=False)
                _model_error = None
                return _model_instance
        except Exception as exc:
            _model_error = str(exc)
            _model_instance = None
            logger.warning(
                "SentenceTransformer '%s' unavailable (%s); falling back to offline hash encoder.",
                EMBEDDING_MODEL_NAME,
                exc,
            )
            return None


def get_active_model_name() -> Tuple[str, bool]:
    """Return (active_model_name, fallback_used)."""
    if _custom_encoder is not None:
        return (_custom_model_name or EMBEDDING_MODEL_NAME), False
    model = _load_sentence_transformer()
    if model is not None:
        return EMBEDDING_MODEL_NAME, False
    return FALLBACK_MODEL_NAME, True


def get_embedding_status() -> Dict[str, Any]:
    return {
        "configured_model": EMBEDDING_MODEL_NAME,
        "device": EMBEDDING_DEVICE,
        "local_only": EMBEDDING_LOCAL_ONLY,
        "loaded": _model_instance is not None or _custom_encoder is not None,
        "fallback_active": _model_instance is None and _custom_encoder is None and _model_attempted,
        "error": _model_error,
    }


def encode_texts(texts: List[str]) -> Tuple[List[List[float]], str, bool]:
    """
    Encode a list of texts into normalized vectors.
    Returns (vectors, model_name_used, fallback_used).
    Uses caching and deduplication to avoid duplicate embedding computation.
    """
    if not texts:
        model_name, fallback_used = get_active_model_name()
        return [], model_name, fallback_used

    if _custom_encoder is not None:
        active_model = _custom_model_name or EMBEDDING_MODEL_NAME
        fallback_used = False
        encode_batch_fn = lambda batch: [_normalize_vector(v) for v in _custom_encoder(batch)]
    else:
        model = _load_sentence_transformer()
        if model is not None:
            active_model = EMBEDDING_MODEL_NAME
            fallback_used = False

            def encode_batch_fn(batch: List[str]) -> List[List[float]]:
                raw = model.encode(
                    batch,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
                return [_normalize_vector(row.tolist() if hasattr(row, "tolist") else row) for row in raw]
        else:
            active_model = FALLBACK_MODEL_NAME
            fallback_used = True
            encode_batch_fn = lambda batch: [_fallback_encode(t) for t in batch]

    hashes = [compute_content_hash(t) for t in texts]
    results: List[Optional[List[float]]] = [None] * len(texts)
    missing_indices_by_hash: Dict[str, List[int]] = {}
    unique_missing_texts: List[Tuple[str, str]] = []

    with _cache_lock:
        for idx, (text, h) in enumerate(zip(texts, hashes)):
            if not (text or "").strip():
                results[idx] = [0.0] * EMBEDDING_DIMENSION
                continue
            cached = _text_embedding_cache.get((active_model, h))
            if cached is not None:
                results[idx] = cached
            else:
                if h not in missing_indices_by_hash:
                    missing_indices_by_hash[h] = []
                    unique_missing_texts.append((h, text))
                missing_indices_by_hash[h].append(idx)

    if unique_missing_texts:
        try:
            batch_vecs = encode_batch_fn([t for _, t in unique_missing_texts])
        except Exception as exc:
            logger.warning("Embedding encoding failed (%s); using offline fallback.", exc)
            active_model = FALLBACK_MODEL_NAME
            fallback_used = True
            batch_vecs = [_fallback_encode(t) for _, t in unique_missing_texts]

        with _cache_lock:
            for (h, _), vec in zip(unique_missing_texts, batch_vecs):
                _text_embedding_cache[(active_model, h)] = vec
                for idx in missing_indices_by_hash[h]:
                    results[idx] = vec

    final_vectors = [
        v if v is not None else [0.0] * EMBEDDING_DIMENSION for v in results
    ]
    return final_vectors, active_model, fallback_used


def encode_query(text: str) -> Tuple[List[float], str, bool]:
    vectors, model_name, fallback_used = encode_texts([text])
    return vectors[0], model_name, fallback_used


def backfill_memory_embeddings(
    db: Session, batch_size: int = 64, force: bool = False
) -> Dict[str, Any]:
    """
    Safely compute and persist embeddings into `memory_embeddings` for existing memories
    without altering any columns or records in `memories`.
    Skips records that already have up-to-date embeddings for the active model.
    """
    model_name, fallback_used = get_active_model_name()
    if fallback_used:
        return {
            "status": "skipped",
            "reason": "SentenceTransformer model unavailable; fallback vectors are not persisted.",
            "model_name": model_name,
            "total_memories": db.query(Memory).count(),
            "processed": 0,
            "skipped": 0,
        }

    memories = db.query(Memory).all()
    existing_rows = (
        db.query(MemoryEmbedding)
        .filter(MemoryEmbedding.model_name == model_name)
        .all()
    )
    existing_by_mem_id = {row.memory_id: row for row in existing_rows}
    hash_to_embedding = {row.content_hash: row.embedding for row in existing_rows}

    to_upsert: List[Tuple[Memory, str, Optional[List[float]]]] = []
    skipped = 0

    for mem in memories:
        c_hash = compute_content_hash(mem.content)
        existing = existing_by_mem_id.get(mem.id)
        if not force and existing is not None and existing.content_hash == c_hash:
            skipped += 1
            continue
        reused = None if force else hash_to_embedding.get(c_hash)
        to_upsert.append((mem, c_hash, reused))

    reused_count = 0
    encoded_count = 0

    for i in range(0, len(to_upsert), batch_size):
        chunk = to_upsert[i : i + batch_size]
        need_encode = [(idx, mem.content, c_hash) for idx, (mem, c_hash, vec) in enumerate(chunk) if vec is None]

        encoded_vecs: Dict[int, List[float]] = {}
        if need_encode:
            vecs, used_model, used_fallback = encode_texts([c for _, c, _ in need_encode])
            if used_fallback or used_model != model_name:
                return {
                    "status": "aborted",
                    "reason": "Model fell back during backfill; partial changes avoided.",
                    "model_name": used_model,
                    "total_memories": len(memories),
                    "processed": encoded_count + reused_count,
                    "skipped": skipped,
                }
            for (idx, _, c_hash), vec in zip(need_encode, vecs):
                encoded_vecs[idx] = vec
                hash_to_embedding[c_hash] = vec

        for idx, (mem, c_hash, reused) in enumerate(chunk):
            vec = reused if reused is not None else encoded_vecs[idx]
            if reused is not None:
                reused_count += 1
            else:
                encoded_count += 1

            existing = existing_by_mem_id.get(mem.id)
            if existing is not None:
                existing.content_hash = c_hash
                existing.embedding = vec
                existing.dimension = len(vec)
            else:
                row = MemoryEmbedding(
                    memory_id=mem.id,
                    model_name=model_name,
                    content_hash=c_hash,
                    embedding=vec,
                    dimension=len(vec),
                )
                db.add(row)
                existing_by_mem_id[mem.id] = row

        db.commit()

    return {
        "status": "completed",
        "model_name": model_name,
        "total_memories": len(memories),
        "encoded_new": encoded_count,
        "reused_existing_hash": reused_count,
        "skipped_up_to_date": skipped,
    }
