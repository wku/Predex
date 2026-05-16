"""Order Manager: Redis primary store + Postgres для durability.

Ключи Redis:
    order:{order_id}           — JSON OrderRecord
    book:{token_id}:bids       — ZSET, score кодирует price+time для FIFO
    book:{token_id}:asks       — ZSET
    maker:{address}:orders     — SET order_id-ов maker (для bulk operations)
    market:{market_id}         — JSON MarketRecord (короткий TTL кеш)
"""
from __future__ import annotations

import secrets
import time

import msgspec
import structlog
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import models
from app.models.schemas import (
    MarketRecord,
    OrderRecord,
    OrderStatus,
    Side,
    SignedOrder,
)

log = structlog.get_logger()

_encoder = msgspec.json.Encoder()
_order_decoder = msgspec.json.Decoder(OrderRecord)
_market_decoder = msgspec.json.Decoder(MarketRecord)

# Score кодировка для ZSET:
# Хотим: лучшая цена первой, при равной цене — раньше во времени первым (FIFO).
# Для BID (BUY): лучшая = highest price. score = -price * 10^14 + created_at
# Для ASK (SELL): лучшая = lowest price. score = price * 10^14 + created_at
# 10^14 даёт запас на 12 знаков времени (мс) и не пересечётся с микро-USDC ценами
_SCORE_PRICE_SHIFT = 10**14


def _book_score(side: Side, price: int, created_at_ms: int) -> float:
    base = -price if side == Side.BUY else price
    return float(base * _SCORE_PRICE_SHIFT + created_at_ms)


class OrderManager:
    def __init__(self, redis: Redis, session: AsyncSession) -> None:
        self.redis = redis
        self.session = session
        # Импорт здесь чтобы избежать circular
        from app.services.event_publisher import EventPublisher
        self.events = EventPublisher(redis)

    # ============================================================
    # Order CRUD
    # ============================================================

    async def create_order(
        self,
        *,
        signed: SignedOrder,
        order_hash: str,
        market_id: str,
        condition_id: str,
        outcome: int,
        price: int,
    ) -> OrderRecord:
        now = int(time.time() * 1000)
        order_id = f"ord_{now}_{secrets.token_hex(8)}"

        # Размер ордера = tokens
        # BUY: taker_amount = tokens, SELL: maker_amount = tokens
        size = signed.taker_amount if signed.side == Side.BUY else signed.maker_amount

        record = OrderRecord(
            order_id=order_id,
            order_hash=order_hash,
            maker=signed.maker,
            market_id=market_id,
            condition_id=condition_id,
            token_id=signed.token_id,
            outcome=outcome,
            side=signed.side,
            price=price,
            size=size,
            filled_size=0,
            remaining_size=size,
            status=OrderStatus.OPEN,
            salt=signed.salt,
            maker_amount=signed.maker_amount,
            taker_amount=signed.taker_amount,
            expiration=signed.expiration,
            nonce=signed.nonce,
            signature=signed.signature,
            created_at=now,
            updated_at=now,
        )

        await self._persist_redis(record)

        db_order = models.Order(
            order_id=record.order_id,
            order_hash=record.order_hash,
            maker=record.maker,
            market_id=record.market_id,
            condition_id=record.condition_id,
            token_id=record.token_id,
            outcome=record.outcome,
            side=int(record.side),
            price=record.price,
            size=record.size,
            filled_size=0,
            remaining_size=record.remaining_size,
            status=record.status.value,
            salt=record.salt,
            maker_amount=record.maker_amount,
            taker_amount=record.taker_amount,
            expiration=record.expiration,
            nonce=record.nonce,
            signature=record.signature,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
        self.session.add(db_order)
        await self.session.commit()
        await self.events.publish_order(record, event_type="order.new")
        return record

    async def _persist_redis(self, record: OrderRecord) -> None:
        pipe = self.redis.pipeline()
        pipe.set(f"order:{record.order_id}", _encoder.encode(record).decode())
        book_key = f"book:{record.token_id}:" + (
            "bids" if record.side == Side.BUY else "asks"
        )
        pipe.zadd(book_key, {record.order_id: _book_score(record.side, record.price, record.created_at)})
        pipe.sadd(f"maker:{record.maker.lower()}:orders", record.order_id)
        await pipe.execute()

    async def get_order(self, order_id: str) -> OrderRecord | None:
        raw = await self.redis.get(f"order:{order_id}")
        if raw is None:
            return await self._load_from_db(order_id)
        return _order_decoder.decode(raw.encode() if isinstance(raw, str) else raw)

    async def _load_from_db(self, order_id: str) -> OrderRecord | None:
        db_order = await self.session.get(models.Order, order_id)
        if db_order is None:
            return None
        return _db_to_record(db_order)

    async def get_orders_for_token(
        self,
        token_id: str,
        side: Side,
        limit: int = 200,
    ) -> list[OrderRecord]:
        book_key = f"book:{token_id}:" + ("bids" if side == Side.BUY else "asks")
        # ZRANGE по score asc — лучшие первыми (т.к. score уже закодирован правильно)
        order_ids = await self.redis.zrange(book_key, 0, limit - 1)
        if not order_ids:
            return []

        pipe = self.redis.pipeline()
        for oid in order_ids:
            pipe.get(f"order:{oid}")
        raws = await pipe.execute()

        out: list[OrderRecord] = []
        for raw in raws:
            if raw is None:
                continue
            try:
                out.append(_order_decoder.decode(raw.encode() if isinstance(raw, str) else raw))
            except Exception as e:
                log.warning("decode_order.failed", error=str(e))
        return out

    async def update_order_fill(self, order_id: str, fill_amount: int) -> OrderRecord | None:
        record = await self.get_order(order_id)
        if record is None:
            return None

        # Если ордер уже отменён или истёк, не применяем fill. Иначе race
        # с cancel_order/expire_order переписывает терминальный статус
        # обратно на PARTIALLY_FILLED и ордер остаётся "висеть" после
        # успешного DELETE.
        if record.status in (OrderStatus.CANCELLED, OrderStatus.EXPIRED):
            log.warning(
                "update_order_fill.skip_terminal",
                order_id=order_id,
                status=record.status.value,
            )
            return None

        record.filled_size += fill_amount
        record.remaining_size = max(0, record.size - record.filled_size)
        record.updated_at = int(time.time() * 1000)

        if record.remaining_size == 0:
            record.status = OrderStatus.FILLED
            book_key = f"book:{record.token_id}:" + (
                "bids" if record.side == Side.BUY else "asks"
            )
            await self.redis.zrem(book_key, order_id)
        else:
            record.status = OrderStatus.PARTIALLY_FILLED

        await self.redis.set(f"order:{order_id}", _encoder.encode(record).decode())

        # Условный UPDATE: пишем новый статус только если в БД ордер ещё не
        # в терминальном состоянии. Это страхует от случая когда DELETE
        # успел commit'нуться между нашим get_order и UPDATE.
        result = await self.session.execute(
            update(models.Order)
            .where(models.Order.order_id == order_id)
            .where(
                models.Order.status.in_(
                    [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
                )
            )
            .values(
                filled_size=record.filled_size,
                remaining_size=record.remaining_size,
                status=record.status.value,
                updated_at=record.updated_at,
            )
        )
        await self.session.commit()

        # Если UPDATE не задел ни одной строки, значит ордер параллельно
        # перешёл в CANCELLED/EXPIRED/FILLED. Откатываем Redis на актуальное
        # состояние БД, чтобы не остаться с расхождением.
        if result.rowcount == 0:
            fresh = await self.session.execute(
                select(models.Order).where(models.Order.order_id == order_id)
            )
            db_order = fresh.scalar_one_or_none()
            if db_order is not None:
                rebuilt = _db_to_record(db_order)
                await self.redis.set(
                    f"order:{order_id}", _encoder.encode(rebuilt).decode()
                )
                log.warning(
                    "update_order_fill.race_detected",
                    order_id=order_id,
                    db_status=db_order.status,
                )
                return rebuilt

        await self.events.publish_order(record, event_type="order.update")
        return record

    async def cancel_order(self, order_id: str, maker: str) -> bool:
        record = await self.get_order(order_id)
        if record is None:
            return False
        if record.maker.lower() != maker.lower():
            return False

        # Если в Redis уже терминальное состояние, синхронизируем БД и
        # считаем cancel успешным когда ордер уже отменён. Иначе мы
        # оставляем расхождение: Redis CANCELLED, БД OPEN. С точки зрения
        # клиента который шлёт DELETE результат тот же — ордер больше
        # не активен.
        if record.status in (OrderStatus.CANCELLED, OrderStatus.FILLED, OrderStatus.EXPIRED):
            await self.session.execute(
                update(models.Order)
                .where(models.Order.order_id == order_id)
                .where(
                    models.Order.status.in_(
                        [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
                    )
                )
                .values(
                    status=record.status.value,
                    updated_at=int(time.time() * 1000),
                )
            )
            await self.session.commit()
            # Если в Redis статус CANCELLED — операция уже сделана. Если
            # FILLED/EXPIRED — клиент получит false, но ордер не активен.
            return record.status == OrderStatus.CANCELLED

        record.status = OrderStatus.CANCELLED
        record.updated_at = int(time.time() * 1000)

        book_key = f"book:{record.token_id}:" + (
            "bids" if record.side == Side.BUY else "asks"
        )
        pipe = self.redis.pipeline()
        pipe.zrem(book_key, order_id)
        pipe.srem(f"maker:{maker.lower()}:orders", order_id)
        pipe.set(f"order:{order_id}", _encoder.encode(record).decode())
        await pipe.execute()

        await self.session.execute(
            update(models.Order)
            .where(models.Order.order_id == order_id)
            .values(status=OrderStatus.CANCELLED.value, updated_at=record.updated_at)
        )
        await self.session.commit()
        await self.events.publish_order(record, event_type="order.cancel")
        return True

    async def expire_order(self, order_id: str) -> bool:
        """Помечает ордер EXPIRED, убирает из orderbook. Используется block monitor."""
        record = await self.get_order(order_id)
        if record is None or record.status not in (
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
        ):
            return False

        record.status = OrderStatus.EXPIRED
        record.updated_at = int(time.time() * 1000)

        book_key = f"book:{record.token_id}:" + (
            "bids" if record.side == Side.BUY else "asks"
        )
        pipe = self.redis.pipeline()
        pipe.zrem(book_key, order_id)
        pipe.set(f"order:{order_id}", _encoder.encode(record).decode())
        await pipe.execute()

        await self.session.execute(
            update(models.Order)
            .where(models.Order.order_id == order_id)
            .values(status=OrderStatus.EXPIRED.value, updated_at=record.updated_at)
        )
        await self.session.commit()
        await self.events.publish_order(record, event_type="order.expired")
        return True

    async def get_user_orders(self, maker: str, limit: int = 200) -> list[OrderRecord]:
        """Возвращает все ордера maker'а (включая closed) из Postgres."""
        stmt = (
            select(models.Order)
            .where(models.Order.maker == maker)
            .order_by(models.Order.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return [_db_to_record(r) for r in rows]

    async def get_active_orders_by_market(self, market_id: str) -> list[OrderRecord]:
        """Активные ордера в market (для matching engine MINT/MERGE)."""
        stmt = select(models.Order).where(
            (models.Order.market_id == market_id)
            & models.Order.status.in_(
                [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
            )
        )
        result = await self.session.execute(stmt)
        return [_db_to_record(r) for r in result.scalars().all()]

    async def get_order_count(self) -> int:
        stmt = select(models.Order).where(
            models.Order.status.in_(
                [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
            )
        )
        result = await self.session.execute(stmt)
        return len(list(result.scalars().all()))

    # ============================================================
    # Market CRUD
    # ============================================================

    async def get_market(self, market_id: str) -> MarketRecord | None:
        # Сначала из Redis (кеш 60 сек)
        cached = await self.redis.get(f"market:{market_id}")
        if cached:
            return _market_decoder.decode(cached.encode() if isinstance(cached, str) else cached)

        db_market = await self.session.get(models.Market, market_id)
        if db_market is None:
            return None
        record = _market_to_record(db_market)
        await self.redis.setex(f"market:{market_id}", 60, _encoder.encode(record).decode())
        return record

    async def create_market(self, record: MarketRecord) -> None:
        db_market = models.Market(
            market_id=record.market_id,
            condition_id=record.condition_id,
            question=record.question,
            creator=record.creator,
            yes_token_id=record.yes_token_id,
            no_token_id=record.no_token_id,
            yes_price=record.yes_price,
            no_price=record.no_price,
            volume_24h=record.volume_24h,
            created_at=record.created_at,
            resolved=record.resolved,
            outcome=record.outcome,
        )
        self.session.add(db_market)
        await self.session.commit()
        await self.redis.delete(f"market:{record.market_id}")

    async def list_markets(self, resolved: bool | None = None) -> list[MarketRecord]:
        stmt = select(models.Market)
        if resolved is not None:
            stmt = stmt.where(models.Market.resolved == resolved)
        stmt = stmt.order_by(models.Market.created_at.desc())
        result = await self.session.execute(stmt)
        return [_market_to_record(m) for m in result.scalars().all()]

    async def update_market_prices(
        self, market_id: str, yes_price: int, no_price: int
    ) -> None:
        await self.session.execute(
            update(models.Market)
            .where(models.Market.market_id == market_id)
            .values(yes_price=yes_price, no_price=no_price)
        )
        await self.session.commit()
        await self.redis.delete(f"market:{market_id}")

    async def mark_market_resolved(self, market_id: str, outcome: int) -> None:
        await self.session.execute(
            update(models.Market)
            .where(models.Market.market_id == market_id)
            .values(resolved=True, outcome=outcome)
        )
        await self.session.commit()
        await self.redis.delete(f"market:{market_id}")

    async def add_volume(self, market_id: str, amount_usdc: int) -> None:
        from sqlalchemy import bindparam
        await self.session.execute(
            update(models.Market)
            .where(models.Market.market_id == market_id)
            .values(volume_24h=models.Market.volume_24h + bindparam("amt", amount_usdc))
        )
        await self.session.commit()
        await self.redis.delete(f"market:{market_id}")

    # ============================================================
    # Recovery: восстановить orderbook из Postgres при старте
    # ============================================================

    async def restore_from_db(self) -> int:
        """При рестарте: переливает активные ордера из Postgres в Redis."""
        stmt = select(models.Order).where(
            models.Order.status.in_(
                [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
            )
        )
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        count = 0
        for db_order in rows:
            record = _db_to_record(db_order)
            await self._persist_redis(record)
            count += 1
        log.info("orderbook.restored", count=count)
        return count


def _db_to_record(db_order: models.Order) -> OrderRecord:
    return OrderRecord(
        order_id=db_order.order_id,
        order_hash=db_order.order_hash,
        maker=db_order.maker,
        market_id=db_order.market_id,
        condition_id=db_order.condition_id,
        token_id=db_order.token_id,
        outcome=db_order.outcome,
        side=Side(db_order.side),
        price=db_order.price,
        size=db_order.size,
        filled_size=db_order.filled_size,
        remaining_size=db_order.remaining_size,
        status=OrderStatus(db_order.status),
        salt=db_order.salt,
        maker_amount=db_order.maker_amount,
        taker_amount=db_order.taker_amount,
        expiration=db_order.expiration,
        nonce=db_order.nonce,
        signature=db_order.signature,
        created_at=db_order.created_at,
        updated_at=db_order.updated_at,
    )


def _market_to_record(m: models.Market) -> MarketRecord:
    return MarketRecord(
        market_id=m.market_id,
        condition_id=m.condition_id,
        question=m.question,
        creator=m.creator,
        yes_token_id=m.yes_token_id,
        no_token_id=m.no_token_id,
        yes_price=m.yes_price,
        no_price=m.no_price,
        volume_24h=m.volume_24h,
        created_at=m.created_at,
        resolved=m.resolved,
        outcome=m.outcome,
    )
