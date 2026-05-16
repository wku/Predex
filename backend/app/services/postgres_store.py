"""Postgres-only OrderStore (альтернатива Redis для production).

Если ваш профиль нагрузки не требует sub-100ms latency на read стакана —
Postgres вполне справляется и упрощает архитектуру (один primary store,
никакой синхронизации между двумя БД, никаких inconsistency при перезапуске).

Стакан вычисляется через JOIN+ORDER BY+LIMIT с индексом ix_orders_book
(token_id, side, price, status). Для большинства рынков с глубиной до 1000
ордеров это <5ms.

Activation
    Установить в env: ORDER_STORE_BACKEND=postgres
    Дефолт остаётся redis для backward compatibility.

Особенности
- Все CRUD ордеров идут только через Postgres
- pub/sub события всё ещё через Redis (это event bus, не store)
- heartbeat и ioc_marker остаются в Redis (короткоживущие counters)
- кеш market'а тоже в Redis (но с fallback на Postgres)
"""
from __future__ import annotations

import secrets
import time

import structlog
from redis.asyncio import Redis
from sqlalchemy import and_, select, update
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


class PostgresOrderStore:
    """Реализация OrderStore поверх Postgres.

    Совместима с интерфейсом OrderManager (Redis-based). Через duck typing
    drop-in replacement.
    """

    def __init__(self, redis: Redis, session: AsyncSession) -> None:
        self.redis = redis  # только для pub/sub и кеша market'а
        self.session = session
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

        size = signed.taker_amount if signed.side == Side.BUY else signed.maker_amount

        db_order = models.Order(
            order_id=order_id,
            order_hash=order_hash,
            maker=signed.maker,
            market_id=market_id,
            condition_id=condition_id,
            token_id=signed.token_id,
            outcome=outcome,
            side=int(signed.side),
            price=price,
            size=size,
            filled_size=0,
            remaining_size=size,
            status=OrderStatus.OPEN.value,
            salt=signed.salt,
            maker_amount=signed.maker_amount,
            taker_amount=signed.taker_amount,
            expiration=signed.expiration,
            nonce=signed.nonce,
            signature=signed.signature,
            created_at=now,
            updated_at=now,
        )
        self.session.add(db_order)
        await self.session.commit()
        await self.session.refresh(db_order)
        record = _db_to_record(db_order)
        await self.events.publish_order(record, event_type="order.new")
        return record

    async def get_order(self, order_id: str) -> OrderRecord | None:
        db = await self.session.get(models.Order, order_id)
        return _db_to_record(db) if db else None

    async def get_orders_for_token(
        self,
        token_id: str,
        side: Side,
        limit: int = 200,
    ) -> list[OrderRecord]:
        """Активные ордера по token_id+side. Price-time priority.

        BUY: лучшие цены = highest price first
        SELL: лучшие цены = lowest price first
        """
        order_by_price = (
            models.Order.price.desc() if side == Side.BUY else models.Order.price.asc()
        )
        stmt = (
            select(models.Order)
            .where(
                and_(
                    models.Order.token_id == token_id,
                    models.Order.side == int(side),
                    models.Order.status.in_(
                        [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
                    ),
                    models.Order.remaining_size > 0,
                )
            )
            .order_by(order_by_price, models.Order.created_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [_db_to_record(o) for o in result.scalars().all()]

    async def update_order_fill(self, order_id: str, fill_amount: int) -> OrderRecord | None:
        db = await self.session.get(models.Order, order_id)
        if db is None:
            return None

        db.filled_size += fill_amount
        db.remaining_size = max(0, db.size - db.filled_size)
        db.updated_at = int(time.time() * 1000)
        if db.remaining_size == 0:
            db.status = OrderStatus.FILLED.value
        else:
            db.status = OrderStatus.PARTIALLY_FILLED.value

        await self.session.commit()
        await self.session.refresh(db)
        record = _db_to_record(db)
        await self.events.publish_order(record, event_type="order.update")
        return record

    async def cancel_order(self, order_id: str, maker: str) -> bool:
        db = await self.session.get(models.Order, order_id)
        if db is None or db.maker.lower() != maker.lower():
            return False
        if db.status in (
            OrderStatus.CANCELLED.value,
            OrderStatus.FILLED.value,
            OrderStatus.EXPIRED.value,
        ):
            return False
        db.status = OrderStatus.CANCELLED.value
        db.updated_at = int(time.time() * 1000)
        await self.session.commit()
        await self.session.refresh(db)
        await self.events.publish_order(_db_to_record(db), event_type="order.cancel")
        return True

    async def expire_order(self, order_id: str) -> bool:
        db = await self.session.get(models.Order, order_id)
        if db is None or db.status not in (
            OrderStatus.OPEN.value,
            OrderStatus.PARTIALLY_FILLED.value,
        ):
            return False
        db.status = OrderStatus.EXPIRED.value
        db.updated_at = int(time.time() * 1000)
        await self.session.commit()
        await self.session.refresh(db)
        await self.events.publish_order(_db_to_record(db), event_type="order.expired")
        return True

    async def get_user_orders(self, maker: str, limit: int = 200) -> list[OrderRecord]:
        stmt = (
            select(models.Order)
            .where(models.Order.maker == maker)
            .order_by(models.Order.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [_db_to_record(r) for r in result.scalars().all()]

    async def get_active_orders_by_market(self, market_id: str) -> list[OrderRecord]:
        stmt = select(models.Order).where(
            and_(
                models.Order.market_id == market_id,
                models.Order.status.in_(
                    [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
                ),
            )
        )
        result = await self.session.execute(stmt)
        return [_db_to_record(r) for r in result.scalars().all()]

    async def get_order_count(self) -> int:
        from sqlalchemy import func
        stmt = select(func.count(models.Order.order_id)).where(
            models.Order.status.in_(
                [OrderStatus.OPEN.value, OrderStatus.PARTIALLY_FILLED.value]
            )
        )
        result = await self.session.execute(stmt)
        return int(result.scalar() or 0)

    # ============================================================
    # Market CRUD (с Redis кешом)
    # ============================================================

    async def get_market(self, market_id: str) -> MarketRecord | None:
        import msgspec
        from app.models.schemas import MarketRecord as MR
        cached = await self.redis.get(f"market:{market_id}")
        if cached:
            return msgspec.json.Decoder(MR).decode(
                cached.encode() if isinstance(cached, str) else cached
            )
        db_market = await self.session.get(models.Market, market_id)
        if db_market is None:
            return None
        record = _market_to_record(db_market)
        await self.redis.setex(
            f"market:{market_id}", 60, msgspec.json.encode(record).decode()
        )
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

    async def restore_from_db(self) -> int:
        """В Postgres-only варианте restore не нужен — данные уже там."""
        log.info("postgres_store.no_restore_needed")
        return 0
