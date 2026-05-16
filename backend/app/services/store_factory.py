"""Фабрика OrderStore. Выбор между Redis (default) и Postgres через env."""
from __future__ import annotations

import os

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession


def get_order_store(redis: Redis, session: AsyncSession):
    """Возвращает либо OrderManager (Redis) либо PostgresOrderStore.

    Управляется env ORDER_STORE_BACKEND=redis|postgres. По умолчанию redis.
    """
    backend = os.environ.get("ORDER_STORE_BACKEND", "redis").lower()
    if backend == "postgres":
        from app.services.postgres_store import PostgresOrderStore
        return PostgresOrderStore(redis, session)
    from app.services.order_manager import OrderManager
    return OrderManager(redis, session)
