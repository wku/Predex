"""Event publisher через Redis pub/sub.

Используется matching engine, settlement worker и order manager для уведомления
WebSocket handlers о изменениях. Сами потребители подписываются через
Redis subscribe в WS handlers.

Каналы
    pub:orderbook:{market_id}:{outcome}  — изменения стакана (новый ордер, fill, cancel)
    pub:trades:{market_id}               — новые трейды
    pub:user:{address}                   — события для конкретного пользователя
"""
from __future__ import annotations

import msgspec
import structlog
from redis.asyncio import Redis

from app.models.schemas import OrderRecord, TradeRecord

log = structlog.get_logger()

_encoder = msgspec.json.Encoder()


def _payload(event_type: str, data: dict) -> str:
    return _encoder.encode({"type": event_type, "data": data}).decode()


class EventPublisher:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def publish_order(self, order: OrderRecord, event_type: str = "order.update") -> None:
        """Публикует событие об ордере. event_type: order.new / order.update / order.cancel."""
        try:
            payload = _payload(
                event_type,
                {
                    "order_id": order.order_id,
                    "market_id": order.market_id,
                    "outcome": order.outcome,
                    "token_id": order.token_id,
                    "side": int(order.side),
                    "price": order.price,
                    "size": order.size,
                    "remaining_size": order.remaining_size,
                    "filled_size": order.filled_size,
                    "status": order.status.value,
                    "maker": order.maker,
                    "updated_at": order.updated_at,
                },
            )
            # Orderbook channel
            await self.redis.publish(
                f"pub:orderbook:{order.market_id}:{order.outcome}",
                payload,
            )
            # User channel
            await self.redis.publish(f"pub:user:{order.maker.lower()}", payload)
        except Exception as e:
            log.warning("publish.order_failed", error=str(e))

    async def publish_trade(self, trade: TradeRecord) -> None:
        try:
            payload = _payload(
                "trade.new",
                {
                    "trade_id": trade.trade_id,
                    "market_id": trade.market_id,
                    "maker": trade.maker,
                    "taker": trade.taker,
                    "token_id": trade.token_id,
                    "price": trade.price,
                    "size": trade.size,
                    "kind": trade.kind.value,
                    "timestamp": trade.timestamp,
                    "tx_hash": trade.tx_hash,
                },
            )
            await self.redis.publish(f"pub:trades:{trade.market_id}", payload)
            await self.redis.publish(f"pub:user:{trade.maker.lower()}", payload)
            await self.redis.publish(f"pub:user:{trade.taker.lower()}", payload)
        except Exception as e:
            log.warning("publish.trade_failed", error=str(e))

    async def publish_orderbook_snapshot(self, market_id: str, outcome: int, snapshot: dict) -> None:
        """Публикует полный snapshot стакана. Используется как periodic refresh."""
        try:
            payload = _payload("orderbook.snapshot", snapshot)
            await self.redis.publish(f"pub:orderbook:{market_id}:{outcome}", payload)
        except Exception as e:
            log.warning("publish.snapshot_failed", error=str(e))
