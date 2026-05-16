"""Markets endpoints."""
from __future__ import annotations

import secrets
import time

import structlog
from litestar import Controller, Response, get, post
from litestar.di import Provide
from litestar.exceptions import HTTPException, NotFoundException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session
from app.db.redis_client import redis_dependency
from app.models.schemas import (
    CreateMarketRequest,
    MarketRecord,
    ResolveMarketRequest,
)
from app.services.order_manager import OrderManager
from app.services.web3_client import get_web3_client
from app.utils.admin_auth import require_admin_token
from app.utils.eip712 import derive_position_id

log = structlog.get_logger()


async def om_dep(redis: Redis, session: AsyncSession) -> OrderManager:
    return OrderManager(redis, session)


class MarketsController(Controller):
    path = "/api/markets"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
    }

    @get("/")
    async def list_markets(self, om: OrderManager) -> list[MarketRecord]:
        return await om.list_markets()

    @get("/{market_id:str}")
    async def get_market(self, market_id: str, om: OrderManager) -> MarketRecord:
        market = await om.get_market(market_id)
        if market is None:
            raise NotFoundException(f"Market {market_id} not found")
        return market

    @post("/", guards=[require_admin_token])
    async def create_market(
        self,
        data: CreateMarketRequest,
        om: OrderManager,
    ) -> MarketRecord:
        """Admin only. Создаёт condition в CTF и market запись."""
        web3 = get_web3_client()
        oracle = web3.admin.address

        # 1. prepareCondition
        try:
            tx_hash = await web3.prepare_condition(oracle, data.question_id)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"prepareCondition tx failed: {e}")

        condition_id = await web3.parse_condition_id_from_receipt(tx_hash)
        if condition_id is None:
            raise HTTPException(status_code=500, detail="Could not parse conditionId from receipt")

        # 2. Считаем position IDs offchain (формула совпадает с CTF.getPositionId)
        yes_pid = derive_position_id(condition_id, 0)
        no_pid = derive_position_id(condition_id, 1)

        # 3. Создаём market запись
        now = int(time.time() * 1000)
        market_id = f"mkt_{now}_{secrets.token_hex(8)}"

        record = MarketRecord(
            market_id=market_id,
            condition_id=condition_id,
            question=data.question,
            creator=oracle,
            yes_token_id=yes_pid,
            no_token_id=no_pid,
            yes_price=500_000,
            no_price=500_000,
            volume_24h=0,
            created_at=now,
            resolved=False,
        )
        await om.create_market(record)

        log.info("market.created", market_id=market_id, condition_id=condition_id)
        return record


class AdminController(Controller):
    path = "/api/admin"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
    }
    guards = [require_admin_token]

    @post("/resolve")
    async def resolve_market(
        self,
        data: ResolveMarketRequest,
        om: OrderManager,
    ) -> Response:
        """Admin резолюция. Вызывает reportPayout на CTF."""
        market = await om.get_market(data.market_id)
        if market is None:
            raise NotFoundException(f"Market {data.market_id} not found")
        if market.resolved:
            raise HTTPException(status_code=400, detail="Market already resolved")
        if data.outcome not in (0, 1):
            raise HTTPException(status_code=400, detail="outcome must be 0 or 1")

        web3 = get_web3_client()
        payouts = (1, 0) if data.outcome == 0 else (0, 1)

        try:
            tx_hash = await web3.report_payout(market.condition_id, payouts)
            await web3.wait_for_receipt(tx_hash)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"reportPayout failed: {e}")

        await om.mark_market_resolved(data.market_id, data.outcome)
        log.info(
            "market.resolved",
            market_id=data.market_id,
            outcome=data.outcome,
            tx_hash=tx_hash,
        )
        return Response(content={"tx_hash": tx_hash, "outcome": data.outcome})
