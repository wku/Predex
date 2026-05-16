"""Settlement Service. Очередь и worker отправляющий matched trades в контракт.

Семантика filled в контракте:
- SELL: filledAmount хранится в tokens
- BUY:  filledAmount хранится в USDC
Поэтому для идемпотентной проверки `_already_settled_on_chain` нужно знать
side каждого ордера в паре и сравнивать с правильной единицей.

Recovery: при старте сервиса забираем из БД все trades с settled=False и
ставим в очередь повторно. Это страховка от падения между persist и send_tx.
"""
from __future__ import annotations

import asyncio
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import models
from app.models.schemas import OrderRecord, OrderStatus, Side, TradeKind, TradeRecord
from app.services.web3_client import Web3Client

log = structlog.get_logger()


class SettlementService:
    MAX_RETRIES = 3
    RETRY_BACKOFF_BASE_SEC = 5

    # Terminal revert reasons — ретрай бесполезен
    _TERMINAL_REVERTS = ("InvalidNonce", "OrderCancelled", "OrderExpired", "InvalidSignature")

    def __init__(
        self,
        web3: Web3Client,
        session_factory: async_sessionmaker,
        enabled: bool = True,
        maker_fee_bps: int = 0,
        taker_fee_bps: int = 50,
    ) -> None:
        self.web3 = web3
        self.session_factory = session_factory
        self.enabled = enabled
        self.maker_fee_bps = maker_fee_bps
        self.taker_fee_bps = taker_fee_bps
        self._queue: asyncio.Queue[tuple] = asyncio.Queue(maxsize=1000)
        self._worker_task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._worker())
        # Recovery: подбираем неуспешные trades из БД
        recovered = await self._recover_pending()
        log.info("settlement.started", enabled=self.enabled, recovered=recovered)

    async def stop(self) -> None:
        self._running = False
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        log.info("settlement.stopped")

    # ============================================================
    # Public submit methods
    # ============================================================

    async def submit_normal(self, trade: TradeRecord, maker: OrderRecord, taker: OrderRecord) -> None:
        await self._persist_trade(trade, settled=False)
        if self.enabled:
            await self._queue.put(("normal", trade, maker, taker))

    async def submit_mint(
        self, trade: TradeRecord, buyer1: OrderRecord, buyer2: OrderRecord, condition_id: str
    ) -> None:
        await self._persist_trade(trade, settled=False)
        if self.enabled:
            await self._queue.put(("mint", trade, buyer1, buyer2, condition_id))

    async def submit_merge(
        self, trade: TradeRecord, seller1: OrderRecord, seller2: OrderRecord, condition_id: str
    ) -> None:
        await self._persist_trade(trade, settled=False)
        if self.enabled:
            await self._queue.put(("merge", trade, seller1, seller2, condition_id))

    # ============================================================
    # Recovery
    # ============================================================

    async def _recover_pending(self) -> int:
        """При старте берёт все settled=False trades и переотправляет.

        Перед отправкой проверяет on-chain — если уже settled (например после
        внепланового рестарта но успешной транзакции), помечает settled=True
        и не переотправляет.
        """
        if not self.enabled:
            return 0

        async with self.session_factory() as session:
            stmt = select(models.Trade).where(models.Trade.settled.is_(False))
            result = await session.execute(stmt)
            pending = list(result.scalars().all())

        count = 0
        for db_trade in pending:
            # Восстанавливаем OrderRecord для обоих участников из БД
            try:
                trade, maker, taker = await self._rebuild_from_db(db_trade)
            except Exception as e:
                log.warning("settlement.recover.rebuild_failed", trade_id=db_trade.trade_id, error=str(e))
                continue

            kind = db_trade.kind.lower()
            # Проверим on-chain состояние перед очередью
            order_hashes_with_side = [
                (maker.order_hash, maker.side, maker),
                (taker.order_hash, taker.side, taker),
            ]
            if await self._already_settled_on_chain(order_hashes_with_side, trade):
                await self._update_trade_settled(trade.trade_id, None, True)
                log.info("settlement.recover.already_settled", trade_id=trade.trade_id)
                continue

            if kind == "normal":
                await self._queue.put(("normal", trade, maker, taker))
            elif kind == "mint":
                await self._queue.put(("mint", trade, maker, taker, trade.condition_id))
            elif kind == "merge":
                await self._queue.put(("merge", trade, maker, taker, trade.condition_id))
            else:
                log.warning("settlement.recover.unknown_kind", kind=kind)
                continue
            count += 1
        return count

    async def _rebuild_from_db(self, db_trade: models.Trade) -> tuple[TradeRecord, OrderRecord, OrderRecord]:
        """Восстанавливает TradeRecord и обе стороны OrderRecord из Postgres."""
        from app.services.order_manager import _db_to_record

        async with self.session_factory() as session:
            maker_db = await session.get(models.Order, db_trade.maker_order_id)
            taker_db = await session.get(models.Order, db_trade.taker_order_id)
            if maker_db is None or taker_db is None:
                raise ValueError("orders not found")

            trade = TradeRecord(
                trade_id=db_trade.trade_id,
                market_id=db_trade.market_id,
                condition_id=db_trade.condition_id,
                maker=db_trade.maker,
                taker=db_trade.taker,
                maker_order_id=db_trade.maker_order_id,
                taker_order_id=db_trade.taker_order_id,
                token_id=db_trade.token_id,
                price=db_trade.price,
                size=db_trade.size,
                kind=TradeKind(db_trade.kind),
                timestamp=db_trade.timestamp,
                tx_hash=db_trade.tx_hash,
                settled=False,
            )
            return trade, _db_to_record(maker_db), _db_to_record(taker_db)

    # ============================================================
    # Worker
    # ============================================================

    async def _worker(self) -> None:
        while self._running:
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            await self._process_item_with_retry(item)

    async def _process_item_with_retry(self, item: tuple) -> None:
        kind = item[0]
        trade: TradeRecord = item[1]

        if kind == "normal":
            o1, o2 = item[2], item[3]
        elif kind in ("mint", "merge"):
            o1, o2 = item[2], item[3]
        else:
            log.error("settlement.unknown_kind", kind=kind)
            return

        order_hashes_with_side: list[tuple[str, Side, OrderRecord]] = [
            (o1.order_hash, o1.side, o1),
            (o2.order_hash, o2.side, o2),
        ]

        for attempt in range(self.MAX_RETRIES):
            try:
                if attempt > 0:
                    if await self._already_settled_on_chain(order_hashes_with_side, trade):
                        log.info("settlement.already_on_chain", trade_id=trade.trade_id, attempt=attempt)
                        await self._update_trade_settled(trade.trade_id, None, True)
                        return

                tx = await self._send_fill(item)
                log.info(
                    "settlement.tx.sent",
                    kind=kind,
                    trade_id=trade.trade_id,
                    tx_hash=tx,
                    attempt=attempt + 1,
                )

                receipt = await self.web3.wait_for_receipt(tx, timeout=180)
                success = receipt.get("status") == 1

                if success:
                    await self._update_trade_settled(trade.trade_id, tx, True)
                    log.info("settlement.confirmed", trade_id=trade.trade_id, tx=tx)
                    return

                # Revert. Если уже settled через другой путь — фиксируем success
                if await self._already_settled_on_chain(order_hashes_with_side, trade):
                    await self._update_trade_settled(trade.trade_id, tx, True)
                    log.info("settlement.reverted_but_filled", trade_id=trade.trade_id, tx=tx)
                    return

                log.warning("settlement.reverted", trade_id=trade.trade_id, tx=tx, attempt=attempt + 1)

            except Exception as e:
                msg = str(e)
                if any(t in msg for t in self._TERMINAL_REVERTS):
                    log.error(
                        "settlement.terminal",
                        kind=kind,
                        trade_id=trade.trade_id,
                        reason=msg,
                    )
                    await self._update_trade_settled(trade.trade_id, None, False)
                    return

                log.warning(
                    "settlement.attempt_failed",
                    kind=kind,
                    trade_id=trade.trade_id,
                    attempt=attempt + 1,
                    error=msg,
                )

            if attempt < self.MAX_RETRIES - 1:
                wait_sec = self.RETRY_BACKOFF_BASE_SEC * (2**attempt)
                await asyncio.sleep(wait_sec)

        log.error(
            "settlement.exhausted",
            kind=kind,
            trade_id=trade.trade_id,
            max_retries=self.MAX_RETRIES,
        )
        await self._update_trade_settled(trade.trade_id, None, False)

    async def _send_fill(self, item: tuple) -> str:
        kind = item[0]
        trade: TradeRecord = item[1]
        if kind == "normal":
            return await self.web3.fill_normal(
                item[2], item[3], trade.size, self.maker_fee_bps, self.taker_fee_bps
            )
        if kind == "mint":
            return await self.web3.fill_mint(
                item[2], item[3], item[4], trade.size, self.taker_fee_bps, self.taker_fee_bps
            )
        if kind == "merge":
            return await self.web3.fill_merge(
                item[2], item[3], item[4], trade.size, self.taker_fee_bps, self.taker_fee_bps
            )
        raise ValueError(f"unknown kind {kind}")

    # ============================================================
    # On-chain state checks
    # ============================================================

    async def _already_settled_on_chain(
        self,
        order_hashes_with_side: list[tuple[str, Side, OrderRecord]],
        trade: TradeRecord,
    ) -> bool:
        """Проверяет on-chain что filledAmount у обоих ордеров включает наш trade size.

        Сравнение разное для BUY и SELL:
        - SELL: filled on-chain в tokens, сравниваем с trade.size напрямую
        - BUY:  filled on-chain в USDC. Считаем ожидаемое usdc = trade.size *
                makerAmount / takerAmount (точно так же как контракт)
        """
        try:
            for order_hash, side, order in order_hashes_with_side:
                onchain_filled = await self.web3.get_filled_amount(order_hash)
                expected = self._expected_filled_for_trade(order, trade.size)
                # filled >= expected означает что наш trade уже учтён.
                # Используем >= потому что после нашего trade могли быть другие.
                if onchain_filled >= expected and expected > 0:
                    continue
                return False
            return True
        except Exception as e:
            log.warning("settlement.onchain_check_failed", error=str(e))
            return False

    @staticmethod
    def _expected_filled_for_trade(order: OrderRecord, trade_size_tokens: int) -> int:
        """Ожидаемый прирост filledAmount после исполнения trade_size_tokens.

        - SELL: filled растёт на tokens
        - BUY:  filled растёт на USDC = tokens * makerAmount / takerAmount
        """
        if order.side == Side.SELL:
            return trade_size_tokens
        if order.taker_amount == 0:
            return 0
        return (trade_size_tokens * order.maker_amount) // order.taker_amount

    # ============================================================
    # Persistence helpers
    # ============================================================

    async def _persist_trade(self, trade: TradeRecord, settled: bool) -> None:
        async with self.session_factory() as session:
            db_trade = models.Trade(
                trade_id=trade.trade_id,
                market_id=trade.market_id,
                condition_id=trade.condition_id,
                maker=trade.maker,
                taker=trade.taker,
                maker_order_id=trade.maker_order_id,
                taker_order_id=trade.taker_order_id,
                token_id=trade.token_id,
                price=trade.price,
                size=trade.size,
                kind=trade.kind.value,
                timestamp=trade.timestamp,
                tx_hash=trade.tx_hash,
                settled=settled,
            )
            session.add(db_trade)
            await session.commit()

    async def _update_trade_settled(self, trade_id: str, tx_hash: str | None, settled: bool) -> None:
        async with self.session_factory() as session:
            await session.execute(
                update(models.Trade)
                .where(models.Trade.trade_id == trade_id)
                .values(tx_hash=tx_hash, settled=settled)
            )
            await session.commit()
