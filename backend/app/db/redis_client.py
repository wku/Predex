"""Async Redis client. Используется как primary store для горячих ордеров."""
from __future__ import annotations

from collections.abc import AsyncIterator

import redis.asyncio as redis

from app.core.config import get_settings

_settings = get_settings()
_pool = redis.ConnectionPool.from_url(
    _settings.redis_url,
    max_connections=50,
    decode_responses=True,
)


def get_redis() -> redis.Redis:
    return redis.Redis(connection_pool=_pool)


async def redis_dependency() -> AsyncIterator[redis.Redis]:
    client = get_redis()
    try:
        yield client
    finally:
        # Соединение возвращается в pool, явный close не нужен
        pass
