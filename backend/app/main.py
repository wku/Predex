"""Litestar app — entry point со всеми сервисами priority 3.

Запуск:
    uv run litestar --app app.main:app run --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from litestar import Litestar, get
from litestar.config.cors import CORSConfig
from litestar.openapi import OpenAPIConfig

from app.api.markets import AdminController, MarketsController
from app.api.orderbook import OrderbookController
from app.api.orders import OrdersController, SmartOrdersController
from app.api.portfolio import PortfolioController
from app.api.websockets import market_feed, user_feed
from app.core.config import get_settings
from app.db.database import async_session_factory, engine
from app.db.redis_client import get_redis
from app.models.schemas import HealthResponse
from app.services.block_monitor import BlockMonitor
from app.services.balance_reservation import BalanceReservation
from app.services.event_listener import EventListener
from app.services.heartbeat_manager import HeartbeatWorker
from app.services.matching_engine import MatchingEngine
from app.services.order_manager import OrderManager
from app.services.settlement import SettlementService
from app.services.store_factory import get_order_store
from app.services.web3_client import get_web3_client
from app.utils.rate_limit import RateLimitMiddleware


def _configure_logging(level: str) -> None:
    logging.basicConfig(level=level)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level)),
    )


_log = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: Litestar) -> AsyncGenerator[None, None]:
    s = get_settings()
    _configure_logging(s.log_level)
    _log.info(
        "app.starting",
        chain_id=s.chain_id,
        store=s.order_store_backend,
        event_listener=s.event_listener_enabled,
        heartbeat=s.heartbeat_enabled,
    )

    redis = get_redis()
    web3 = get_web3_client()

    # Восстанавливаем orderbook (только для Redis backend)
    if s.order_store_backend == "redis":
        async with async_session_factory() as session:
            om = OrderManager(redis, session)
            restored = await om.restore_from_db()
            _log.info("app.restored", orders=restored)

    # Settlement worker с retry
    settlement = SettlementService(
        web3=web3,
        session_factory=async_session_factory,
        enabled=s.settlement_enabled,
        maker_fee_bps=s.maker_fee_bps,
        taker_fee_bps=s.taker_fee_bps,
    )
    await settlement.start()

    # Matching engine
    matching_session = async_session_factory()
    matching_store = get_order_store(redis, matching_session)
    reservation = BalanceReservation(redis)
    matching = MatchingEngine(matching_store, settlement, reservation, interval_ms=s.matching_interval_ms)
    await matching.start()

    # Block monitor (auto-expire)
    block_monitor = BlockMonitor(
        web3=web3,
        session_factory=async_session_factory,
        redis=redis,
        reservation=reservation,
        poll_interval_sec=s.block_poll_interval_sec,
    )
    await block_monitor.start()

    # Event listener (on-chain sync)
    event_listener: EventListener | None = None
    if s.event_listener_enabled:
        event_listener = EventListener(
            web3=web3,
            session_factory=async_session_factory,
            redis=redis,
            poll_interval_sec=s.event_poll_interval_sec,
            start_block=s.event_start_block,
        )
        await event_listener.start()

    # Heartbeat worker (auto-cancel при потере связи)
    heartbeat_worker: HeartbeatWorker | None = None
    if s.heartbeat_enabled:
        heartbeat_worker = HeartbeatWorker(
            redis=redis,
            session_factory=async_session_factory,
            check_interval_sec=s.heartbeat_check_interval_sec,
        )
        heartbeat_worker.manager.timeout_sec = s.heartbeat_timeout_sec
        await heartbeat_worker.start()

    app.state.settlement = settlement
    app.state.matching_engine = matching
    app.state.block_monitor = block_monitor
    app.state.event_listener = event_listener
    app.state.heartbeat_worker = heartbeat_worker

    try:
        yield
    finally:
        _log.info("app.shutting_down")
        await matching.stop()
        await block_monitor.stop()
        await settlement.stop()
        if event_listener is not None:
            await event_listener.stop()
        if heartbeat_worker is not None:
            await heartbeat_worker.stop()
        await matching_session.close()
        await redis.aclose()
        await engine.dispose()
        _log.info("app.stopped")


@get("/health")
async def health() -> HealthResponse:
    """Health-check endpoint."""
    async with async_session_factory() as session:
        redis = get_redis()
        store = get_order_store(redis, session)
        count = await store.get_order_count()

    current_block = 0
    try:
        web3 = get_web3_client()
        current_block = await web3.get_block_number()
    except Exception:
        pass

    return HealthResponse(
        status="ok",
        order_count=count,
        matching_engine_running=True,
        block_monitor_running=True,
        current_block=current_block,
    )


def _log_500(request, exc):
    """Логируем 500 с полным traceback. По умолчанию litestar в non-debug
    режиме их прячет, и в логе видно только статус, что блокирует отладку."""
    import traceback
    from litestar.exceptions import HTTPException as LSHTTPException
    from litestar.response import Response

    # HTTPException с 4xx — не наша забота, прокидываем дальше
    if isinstance(exc, LSHTTPException) and exc.status_code < 500:
        return Response(
            content={"status_code": exc.status_code, "detail": exc.detail},
            status_code=exc.status_code,
        )

    tb = traceback.format_exc()
    _log.error(
        "request.500",
        method=request.method,
        path=request.url.path,
        error=str(exc),
        traceback=tb,
    )
    return Response(
        content={"status_code": 500, "detail": "Internal Server Error"},
        status_code=500,
    )


def _create_app() -> Litestar:
    s = get_settings()
    origins = [o.strip() for o in s.cors_allow_origins.split(",")]
    return Litestar(
        route_handlers=[
            health,
            MarketsController,
            AdminController,
            OrdersController,
            SmartOrdersController,
            OrderbookController,
            PortfolioController,
            market_feed,
            user_feed,
        ],
        lifespan=[lifespan],
        middleware=[RateLimitMiddleware()],
        exception_handlers={Exception: _log_500},
        cors_config=CORSConfig(
            allow_origins=origins,
            allow_methods=["*"],
            allow_headers=["*"],
            allow_credentials=False,
        ),
        openapi_config=OpenAPIConfig(title="CTF CLOB API", version="0.1.0"),
        debug=s.log_level == "DEBUG",
    )


app = _create_app()
