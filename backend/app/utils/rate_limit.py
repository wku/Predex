"""Rate limiting middleware.

Sliding window через Redis sorted sets. Ключ по IP клиента или по адресу maker
(если задан через query/body). Лимиты конфигурируются per-route.

Архитектура
    Каждый endpoint декорируется метаданными rate_limit
    Middleware читает мету, считает запросы в окне через Redis ZADD/ZREMRANGEBYSCORE
    Если превышен лимит — 429 Too Many Requests с Retry-After

Лимиты по умолчанию
    - GET endpoints: 60 req/min на IP
    - POST /api/orders, /api/smart-orders: 30 req/min на IP
    - POST /api/admin/*, POST /api/markets: 10 req/min на IP
"""
from __future__ import annotations

import time

import structlog
from litestar.connection import ASGIConnection
from litestar.exceptions import HTTPException
from litestar.middleware import ASGIMiddleware
from litestar.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings
from app.db.redis_client import get_redis

log = structlog.get_logger()


# (method, path_prefix) -> (limit, window_sec)
DEFAULT_LIMITS: list[tuple[str, str, int, int]] = [
    ("POST", "/api/admin", 10, 60),
    ("POST", "/api/markets", 10, 60),
    ("POST", "/api/orders", 30, 60),
    ("POST", "/api/smart-orders", 30, 60),
    ("DELETE", "/api/orders", 60, 60),
    ("GET", "/", 120, 60),  # дефолт для всех GET
]


def _match_limit(method: str, path: str) -> tuple[int, int] | None:
    for m, prefix, limit, window in DEFAULT_LIMITS:
        if method == m and path.startswith(prefix):
            return limit, window
    return None


def _client_key(scope: Scope) -> str:
    """Идентификатор клиента. По умолчанию — IP, можно расширить до user-id из auth."""
    headers = dict(scope.get("headers", []))
    forwarded = headers.get(b"x-forwarded-for", b"").decode()
    if forwarded:
        return forwarded.split(",")[0].strip()
    client = scope.get("client")
    if client:
        return client[0]
    return "unknown"


class RateLimitMiddleware(ASGIMiddleware):
    """Sliding window rate limiter через Redis."""

    async def handle(self, scope: Scope, receive: Receive, send: Send, next_app: ASGIApp) -> None:
        if scope["type"] != "http":
            await next_app(scope, receive, send)
            return

        if not get_settings().rate_limit_enabled:
            await next_app(scope, receive, send)
            return

        method = scope["method"]
        path = scope["path"]

        # WebSocket и health не лимитируем
        if path == "/health" or path.startswith("/schema") or path.startswith("/ws/"):
            await next_app(scope, receive, send)
            return

        limit_match = _match_limit(method, path)
        if limit_match is None:
            await next_app(scope, receive, send)
            return

        limit, window_sec = limit_match
        client = _client_key(scope)
        key = f"ratelimit:{method}:{path}:{client}"

        redis = get_redis()
        now_ms = int(time.time() * 1000)
        window_ms = window_sec * 1000

        try:
            pipe = redis.pipeline()
            # Удаляем устаревшие записи
            pipe.zremrangebyscore(key, 0, now_ms - window_ms)
            # Добавляем текущий запрос
            pipe.zadd(key, {f"{now_ms}:{client}:{path}": now_ms})
            # Считаем количество в окне
            pipe.zcard(key)
            # TTL чтобы ключ не висел вечно
            pipe.expire(key, window_sec + 5)
            results = await pipe.execute()
            current_count = results[2]
        except Exception as e:
            log.warning("ratelimit.redis_failed", error=str(e))
            # На сбое Redis — пропускаем без лимита
            await next_app(scope, receive, send)
            return

        if current_count > limit:
            retry_after = window_sec
            log.warning(
                "ratelimit.exceeded",
                client=client,
                method=method,
                path=path,
                count=current_count,
                limit=limit,
            )
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded: {limit} per {window_sec}s",
                headers={"Retry-After": str(retry_after)},
            )

        await next_app(scope, receive, send)
