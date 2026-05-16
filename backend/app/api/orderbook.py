"""Orderbook endpoints — aggregated bids/asks."""
from __future__ import annotations

import time
from collections import defaultdict

from litestar import Controller, get
from litestar.di import Provide
from litestar.exceptions import NotFoundException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session
from app.db.redis_client import redis_dependency
from app.models.schemas import (
    OrderRecord,
    OrderbookLevel,
    OrderbookSnapshot,
    Side,
)
from app.services.order_manager import OrderManager


async def om_dep(redis: Redis, session: AsyncSession) -> OrderManager:
    return OrderManager(redis, session)


class OrderbookController(Controller):
    path = "/api/orderbook"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
    }

    @get("/{market_id:str}/{outcome:int}")
    async def get_book(
        self,
        market_id: str,
        outcome: int,
        om: OrderManager,
    ) -> OrderbookSnapshot:
        market = await om.get_market(market_id)
        if market is None:
            raise NotFoundException(f"Market {market_id} not found")
        if outcome not in (0, 1):
            raise NotFoundException("Outcome must be 0 or 1")

        token_id = market.yes_token_id if outcome == 0 else market.no_token_id

        bids = await om.get_orders_for_token(token_id, Side.BUY, limit=500)
        asks = await om.get_orders_for_token(token_id, Side.SELL, limit=500)

        bid_levels = _aggregate(bids)
        ask_levels = _aggregate(asks)

        bid_levels.sort(key=lambda x: -x.price)
        ask_levels.sort(key=lambda x: x.price)

        return OrderbookSnapshot(
            market_id=market_id,
            token_id=token_id,
            bids=bid_levels,
            asks=ask_levels,
            last_updated=int(time.time() * 1000),
        )


def _aggregate(orders: list[OrderRecord]) -> list[OrderbookLevel]:
    levels: dict[int, list[int]] = defaultdict(list)
    for o in orders:
        if o.remaining_size > 0 and o.status.value in (
            "OPEN", "PARTIALLY_FILLED",
        ):
            levels[o.price].append(o.remaining_size)
    return [
        OrderbookLevel(price=p, size=sum(sizes), order_count=len(sizes))
        for p, sizes in levels.items()
    ]
