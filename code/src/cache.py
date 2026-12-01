from threading import Lock
from typing import Any, Dict, List, Optional
from cachetools import TTLCache

# 5-minute (300s) TTL cache for per-user Google Calendar events
_calendar_events_cache: TTLCache = TTLCache(maxsize=256, ttl=300)
# 10-minute (600s) TTL cache for single-use OAuth state nonces
_oauth_state_cache: TTLCache = TTLCache(maxsize=1024, ttl=600)
_cache_lock = Lock()


def get_cached_events(user_id: str) -> Optional[List[Dict[str, Any]]]:
    with _cache_lock:
        events = _calendar_events_cache.get(user_id)
        return list(events) if events is not None else None


def set_cached_events(user_id: str, events: List[Dict[str, Any]]) -> None:
    with _cache_lock:
        _calendar_events_cache[user_id] = list(events)


def invalidate_user_cache(user_id: str) -> None:
    with _cache_lock:
        _calendar_events_cache.pop(user_id, None)


def store_oauth_state(nonce: str, user_id: str) -> None:
    with _cache_lock:
        _oauth_state_cache[nonce] = user_id


def consume_oauth_state(nonce: str) -> Optional[str]:
    with _cache_lock:
        return _oauth_state_cache.pop(nonce, None)


def clear_all_caches() -> None:
    with _cache_lock:
        _calendar_events_cache.clear()
        _oauth_state_cache.clear()
