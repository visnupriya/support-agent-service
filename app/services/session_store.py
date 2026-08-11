import json
import redis

from app.config import get_settings

settings = get_settings()
_redis = redis.from_url(settings.redis_url, decode_responses=True)


def _key(conversation_id: str) -> str:
    return f"conv:{conversation_id}:history"


def get_history(conversation_id: str) -> list[dict]:
    raw = _redis.get(_key(conversation_id))
    return json.loads(raw) if raw else []


def append_message(conversation_id: str, role: str, content: str) -> None:
    history = get_history(conversation_id)
    history.append({"role": role, "content": content})
    # keep only the most recent N turns to bound token usage
    history = history[-settings.max_history_messages :]
    _redis.set(_key(conversation_id), json.dumps(history), ex=settings.session_ttl_seconds)


def clear_history(conversation_id: str) -> None:
    _redis.delete(_key(conversation_id))
