"""Block Monitor.

Раз в N секунд опрашивает текущий блок, проверяет expired ордера (по timestamp),
помечает их EXPIRED и освобождает зарезервированные средства.

Логически polling блокчейна тут не строго нужен (expiration в unix seconds,
можно сравнивать просто с time.time()), но опрос блок-номера попутно
обеспечивает индикацию доступности RPC для health-чека.
"""
from __future__ import annotations

import asyncio
import time

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.schemas import OrderStatus
from app.services.balance_reservation import BalanceReservation
from app.services.order_manager import OrderManager
from app.services.web3_client import Web3Client

log = structlog.get_logger()


class BlockMonitor:
    def __init__(
        self,
        web3: Web3Client,
        session_factory: async_sessionmaker,
        redis,
        reservation: BalanceReservation,
        poll_interval_sec: int = 15,
    ) -> None:
        self.web3 = web3
        self.session_factory = session_factory
        self.redis = redis
        self.reservation = reservation
        self.poll_interval = poll_interval_sec
        self._current_block = 0
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("block_monitor.started", interval=self.poll_interval)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("block_monitor.stopped")

    def is_running(self) -> bool:
        return self._running

    def current_block(self) -> int:
        return self._current_block

    async def _loop(self) -> None:
        while self._running:
            try:
                await self._tick()
            except Exception as e:
                log.error("block_monitor.tick_failed", error=str(e), exc_info=True)
            await asyncio.sleep(self.poll_interval)

    async def _tick(self) -> None:
        new_block = await self.web3.get_block_number()
        if new_block > self._current_block:
            self._current_block = new_block
        await self._expire_orders()

    async def _expire_orders(self) -> None:
        now = int(time.time())
        async with self.session_factory() as session:
            from sqlalchemy import select
            from app.db import models

            stmt = select(models.Order).where(
                models.Order.status.in_(
                    [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
                ),
                models.Order.expiration < now,
            )
            result = await session.execute(stmt)
            expired = list(result.scalars().all())
            if not expired:
                return

            om = OrderManager(self.redis, session)
            for db_order in expired:
                ok = await om.expire_order(db_order.order_id)
                if ok:
                    await self.reservation.release_full(db_order.order_id)

            log.info("block_monitor.expired", count=len(expired))
