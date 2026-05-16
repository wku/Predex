"""On-chain event listener.

Опрашивает контракт CTFExchange на новые события начиная с последнего
обработанного блока.

Слушает:
- OrderFilled: синхронизация filled_amount в БД с on-chain
- OrderCancellationLogged (бывш. OrderCancelled_): помечает order CANCELLED
- NonceIncremented: bulk-cancel всех открытых ордеров maker

Конверсия filled для BUY: используем оригинальные makerAmount/takerAmount
из ордера в БД (без потерь от деривации price).
"""
from __future__ import annotations

import asyncio
import time

import structlog
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import models
from app.models.schemas import OrderStatus, Side
from app.services.web3_client import Web3Client

log = structlog.get_logger()


CONFIRMATIONS = 1
BATCH_BLOCKS = 1000
DEFAULT_POLL_INTERVAL_SEC = 30
LAST_BLOCK_KEY = "events:last_block"


class EventListener:
    def __init__(
        self,
        web3: Web3Client,
        session_factory: async_sessionmaker,
        redis: Redis,
        poll_interval_sec: int = DEFAULT_POLL_INTERVAL_SEC,
        start_block: int | None = None,
    ) -> None:
        self.web3 = web3
        self.session_factory = session_factory
        self.redis = redis
        self.poll_interval = poll_interval_sec
        self.start_block = start_block
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("event_listener.started", interval=self.poll_interval)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("event_listener.stopped")

    def is_running(self) -> bool:
        return self._running

    async def _get_last_block(self) -> int:
        raw = await self.redis.get(LAST_BLOCK_KEY)
        if raw is not None:
            return int(raw)
        if self.start_block is not None:
            return self.start_block
        try:
            current = await self.web3.get_block_number()
            return max(0, current - 100)
        except Exception:
            return 0

    async def _set_last_block(self, block: int) -> None:
        await self.redis.set(LAST_BLOCK_KEY, str(block))

    async def _loop(self) -> None:
        while self._running:
            try:
                await self._scan()
            except Exception as e:
                log.error("event_listener.scan_failed", error=str(e), exc_info=True)
            await asyncio.sleep(self.poll_interval)

    async def _scan(self) -> None:
        try:
            head = await self.web3.get_block_number()
        except Exception as e:
            log.warning("event_listener.head_failed", error=str(e))
            return

        finality = head - CONFIRMATIONS
        if finality <= 0:
            return

        last = await self._get_last_block()
        from_block = last + 1
        to_block = min(finality, from_block + BATCH_BLOCKS - 1)
        if from_block > to_block:
            return

        log.debug("event_listener.scan", from_block=from_block, to_block=to_block)

        try:
            await self._process_order_filled(from_block, to_block)
            await self._process_order_cancelled(from_block, to_block)
            await self._process_nonce_incremented(from_block, to_block)
        except Exception as e:
            log.error("event_listener.process_failed", error=str(e), exc_info=True)
            return

        await self._set_last_block(to_block)

    # ============================================================
    # OrderFilled
    # ============================================================

    async def _process_order_filled(self, from_block: int, to_block: int) -> None:
        try:
            events = await self.web3.exchange.events.OrderFilled.get_logs(
                from_block=from_block, to_block=to_block
            )
        except Exception as e:
            log.warning("event_listener.get_logs_failed", error=str(e))
            return

        if not events:
            return

        log.info("event_listener.events_found", count=len(events), kind="OrderFilled")

        async with self.session_factory() as session:
            for evt in events:
                order_hash = "0x" + evt["args"]["orderHash"].hex()
                tx_hash = (
                    evt["transactionHash"].hex()
                    if hasattr(evt["transactionHash"], "hex")
                    else evt["transactionHash"]
                )
                try:
                    await self._sync_order_from_event(session, order_hash, tx_hash)
                except Exception as e:
                    log.warning(
                        "event_listener.sync_failed", order_hash=order_hash, error=str(e)
                    )
            await session.commit()

    async def _sync_order_from_event(self, session, order_hash: str, tx_hash: str) -> None:
        """Сверяет filled в БД с on-chain. Конверсия зависит от side."""
        stmt = select(models.Order).where(models.Order.order_hash == order_hash)
        result = await session.execute(stmt)
        db_order = result.scalar_one_or_none()
        if db_order is None:
            return

        try:
            onchain_filled = await self.web3.get_filled_amount(order_hash)
        except Exception as e:
            log.warning("event_listener.read_filled_failed", error=str(e))
            return

        # SELL on-chain filled = tokens. BUY on-chain filled = USDC.
        # БД filled_size всегда в tokens.
        if db_order.side == Side.SELL.value:
            db_filled_tokens = onchain_filled
        else:
            # BUY: tokens = USDC * takerAmount / makerAmount (без потерь
            # точности, в отличие от деривации через price)
            if db_order.maker_amount == 0:
                db_filled_tokens = 0
            else:
                db_filled_tokens = (onchain_filled * db_order.taker_amount) // db_order.maker_amount

        if db_filled_tokens > db_order.filled_size:
            new_remaining = max(0, db_order.size - db_filled_tokens)
            new_status = (
                OrderStatus.FILLED.value if new_remaining == 0 else OrderStatus.PARTIALLY_FILLED.value
            )
            db_order.filled_size = db_filled_tokens
            db_order.remaining_size = new_remaining
            db_order.status = new_status
            db_order.updated_at = int(time.time() * 1000)
            log.info(
                "event_listener.synced",
                order_id=db_order.order_id,
                onchain_filled=onchain_filled,
                db_filled_tokens=db_filled_tokens,
                status=new_status,
                tx_hash=tx_hash,
            )

    # ============================================================
    # OrderCancellationLogged (бывш. OrderCancelled_)
    # ============================================================

    async def _process_order_cancelled(self, from_block: int, to_block: int) -> None:
        # Поддерживаем оба имени для backward compatibility со старым ABI
        events = []
        for event_name in ("OrderCancellationLogged", "OrderCancelled_"):
            event = getattr(self.web3.exchange.events, event_name, None)
            if event is None:
                continue
            try:
                events = await event.get_logs(from_block=from_block, to_block=to_block)
                break
            except Exception as e:
                log.debug("event_listener.cancel_event_missing", name=event_name, error=str(e))
                continue

        if not events:
            return

        log.info("event_listener.events_found", count=len(events), kind="OrderCancelled")

        async with self.session_factory() as session:
            for evt in events:
                order_hash = "0x" + evt["args"]["orderHash"].hex()
                try:
                    await self._sync_cancellation_from_event(session, order_hash)
                except Exception as e:
                    log.warning(
                        "event_listener.cancel_sync_failed", order_hash=order_hash, error=str(e)
                    )
            await session.commit()

    async def _sync_cancellation_from_event(self, session, order_hash: str) -> None:
        stmt = select(models.Order).where(models.Order.order_hash == order_hash)
        result = await session.execute(stmt)
        db_order = result.scalar_one_or_none()
        if db_order is None or db_order.status in (
            OrderStatus.CANCELLED.value,
            OrderStatus.FILLED.value,
            OrderStatus.EXPIRED.value,
        ):
            return
        db_order.status = OrderStatus.CANCELLED.value
        db_order.updated_at = int(time.time() * 1000)
        # Также убираем из Redis orderbook
        await self._remove_from_redis_book(db_order)
        log.info("event_listener.synced_cancelled", order_id=db_order.order_id)

    # ============================================================
    # NonceIncremented (bulk cancel)
    # ============================================================

    async def _process_nonce_incremented(self, from_block: int, to_block: int) -> None:
        try:
            events = await self.web3.exchange.events.NonceIncremented.get_logs(
                from_block=from_block, to_block=to_block
            )
        except Exception as e:
            log.warning("event_listener.nonce_logs_failed", error=str(e))
            return

        if not events:
            return

        log.info("event_listener.events_found", count=len(events), kind="NonceIncremented")

        async with self.session_factory() as session:
            for evt in events:
                maker = evt["args"]["maker"]
                new_nonce = evt["args"]["newNonce"]
                await self._bulk_cancel_stale(session, maker, new_nonce)
            await session.commit()

    async def _bulk_cancel_stale(self, session, maker: str, new_nonce: int) -> None:
        """Помечает CANCELLED все открытые ордера maker со старым nonce."""
        stmt = select(models.Order).where(
            (models.Order.maker == maker)
            & (models.Order.nonce < new_nonce)
            & models.Order.status.in_(
                [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
            )
        )
        result = await session.execute(stmt)
        stale = list(result.scalars().all())
        if not stale:
            return

        now = int(time.time() * 1000)
        for db_order in stale:
            db_order.status = OrderStatus.CANCELLED.value
            db_order.updated_at = now
            await self._remove_from_redis_book(db_order)

        log.info("event_listener.bulk_cancelled", maker=maker, count=len(stale), new_nonce=new_nonce)

    async def _remove_from_redis_book(self, db_order) -> None:
        """Убирает ордер из Redis ZSET orderbook. Безопасно если ордера там нет."""
        try:
            book_key = f"book:{db_order.token_id}:" + (
                "bids" if db_order.side == Side.BUY.value else "asks"
            )
            pipe = self.redis.pipeline()
            pipe.zrem(book_key, db_order.order_id)
            pipe.srem(f"maker:{db_order.maker.lower()}:orders", db_order.order_id)
            await pipe.execute()
        except Exception as e:
            log.debug("event_listener.redis_cleanup_failed", error=str(e))
