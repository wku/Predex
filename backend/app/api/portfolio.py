"""Portfolio endpoint. Портирован из server/src/routes/portfolio.ts.

Возвращает позиции и USDC баланс пользователя. Кеш 10 секунд в Redis.
"""
from __future__ import annotations

import time

import msgspec
import structlog
from litestar import Controller, get
from litestar.di import Provide
from litestar.exceptions import HTTPException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session
from app.db.redis_client import redis_dependency
from app.models.schemas import (
    OrderStatus,
    PortfolioPosition,
    PortfolioResponse,
)
from app.services.order_manager import OrderManager
from app.services.web3_client import get_web3_client

log = structlog.get_logger()

_CACHE_TTL_SEC = 10
_encoder = msgspec.json.Encoder()
_decoder = msgspec.json.Decoder(PortfolioResponse)


async def om_dep(redis: Redis, session: AsyncSession) -> OrderManager:
    return OrderManager(redis, session)


class PortfolioController(Controller):
    path = "/api/portfolio"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
    }

    @get("/{address:str}")
    async def get_portfolio(
        self,
        address: str,
        om: OrderManager,
        redis: Redis,
    ) -> PortfolioResponse:
        cache_key = f"portfolio:{address.lower()}"
        cached = await redis.get(cache_key)
        if cached:
            return _decoder.decode(cached.encode() if isinstance(cached, str) else cached)

        web3 = get_web3_client()

        # Список рынков где у юзера были ордера или позиции
        user_orders = await om.get_user_orders(address, limit=500)
        market_ids = {o.market_id for o in user_orders}

        # Дополняем активными рынками если у юзера их немного
        if len(market_ids) < 5:
            for m in await om.list_markets(resolved=False):
                market_ids.add(m.market_id)
                if len(market_ids) >= 10:
                    break

        positions: list[PortfolioPosition] = []
        for mid in market_ids:
            market = await om.get_market(mid)
            if market is None:
                continue
            try:
                yes_bal = await web3.get_position_balance(address, market.yes_token_id)
                no_bal = await web3.get_position_balance(address, market.no_token_id)
            except Exception as e:
                log.warning("portfolio.balance_failed", market_id=mid, error=str(e))
                continue

            if yes_bal == 0 and no_bal == 0:
                continue

            positions.append(
                PortfolioPosition(
                    market_id=market.market_id,
                    condition_id=market.condition_id,
                    question=market.question,
                    yes_token_id=market.yes_token_id,
                    no_token_id=market.no_token_id,
                    yes_balance=yes_bal,
                    no_balance=no_bal,
                    yes_price=market.yes_price,
                    no_price=market.no_price,
                    resolved=market.resolved,
                    outcome=market.outcome,
                )
            )

        try:
            usdc_balance = await web3.get_usdc_balance(address)
        except Exception:
            usdc_balance = 0

        active_orders = [
            o
            for o in user_orders
            if o.status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED)
        ]

        response = PortfolioResponse(
            address=address,
            positions=positions,
            usdc_balance=usdc_balance,
            open_orders_count=len(active_orders),
        )

        await redis.setex(cache_key, _CACHE_TTL_SEC, _encoder.encode(response).decode())
        return response
