"""Heartbeat Manager.

Market makers подключаются через WebSocket и обязаны слать 'heartbeat' раз в N секунд.
Если heartbeat прекращается (потеря соединения, краш бота, network issue), фоновый
worker отменяет все активные ордера этого maker'а через timeout_sec.

Это критично для market makers — они дают много котировок с обеих сторон и при
потере связи могут получить adverse fills.

Реализация
    HeartbeatManager хранит в Redis ключ heartbeat:{address} с TTL = timeout_sec.
    Каждый beat() обновляет TTL.
    Фоновый worker раз в check_interval_sec проходит по всем зарегистрированным maker'ам
    и отменяет ордера тех у кого ключа уже нет (TTL истёк).
"""
from __future__ import annotations

import asyncio
import time

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services.order_manager import OrderManager

log = structlog.get_logger()


DEFAULT_TIMEOUT_SEC = 30
DEFAULT_CHECK_INTERVAL_SEC = 10


class HeartbeatManager:
    """Регистрация и проверка heartbeat. Не запускает фоновых задач сам."""

    def __init__(self, redis: Redis, timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> None:
        self.redis = redis
        self.timeout_sec = timeout_sec

    async def register(self, address: str) -> None:
        """Регистрирует maker'а в активный список и устанавливает initial heartbeat."""
        addr = address.lower()
        await self.redis.sadd("heartbeat:registered", addr)
        await self.redis.setex(f"heartbeat:{addr}", self.timeout_sec, str(int(time.time())))
        log.info("heartbeat.registered", address=addr, timeout=self.timeout_sec)

    async def unregister(self, address: str) -> None:
        addr = address.lower()
        await self.redis.srem("heartbeat:registered", addr)
        await self.redis.delete(f"heartbeat:{addr}")
        log.info("heartbeat.unregistered", address=addr)

    async def beat(self, address: str) -> None:
        """Продлевает heartbeat. Вызывается каждый раз при получении 'heartbeat' от клиента."""
        addr = address.lower()
        await self.redis.setex(f"heartbeat:{addr}", self.timeout_sec, str(int(time.time())))

    async def is_alive(self, address: str) -> bool:
        addr = address.lower()
        return await self.redis.exists(f"heartbeat:{addr}") == 1

    async def list_registered(self) -> list[str]:
        members = await self.redis.smembers("heartbeat:registered")
        return [m.decode() if isinstance(m, bytes) else m for m in members]


class HeartbeatWorker:
    """Фоновый worker. Периодически проверяет heartbeat-status зарегистрированных
    maker'ов и отменяет ордера тех у кого heartbeat истёк."""

    def __init__(
        self,
        redis: Redis,
        session_factory: async_sessionmaker,
        check_interval_sec: int = DEFAULT_CHECK_INTERVAL_SEC,
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory
        self.check_interval = check_interval_sec
        self._task: asyncio.Task | None = None
        self._running = False
        self.manager = HeartbeatManager(redis)

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("heartbeat_worker.started", interval=self.check_interval)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while self._running:
            try:
                await self._tick()
            except Exception as e:
                log.error("heartbeat_worker.tick_failed", error=str(e), exc_info=True)
            await asyncio.sleep(self.check_interval)

    async def _tick(self) -> None:
        registered = await self.manager.list_registered()
        dead = []
        for addr in registered:
            if not await self.manager.is_alive(addr):
                dead.append(addr)

        if not dead:
            return

        log.info("heartbeat_worker.dead_makers", count=len(dead), addrs=dead)

        async with self.session_factory() as session:
            om = OrderManager(self.redis, session)
            for addr in dead:
                orders = await om.get_user_orders(addr, limit=500)
                active = [o for o in orders if o.status.value in ("OPEN", "PARTIALLY_FILLED")]
                cancelled = 0
                for o in active:
                    try:
                        if await om.cancel_order(o.order_id, addr):
                            cancelled += 1
                    except Exception as e:
                        log.warning("heartbeat.cancel_failed", order_id=o.order_id, error=str(e))
                log.info("heartbeat.maker_purged", address=addr, cancelled=cancelled)
                await self.manager.unregister(addr)
