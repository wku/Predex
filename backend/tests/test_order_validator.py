"""Тесты OrderValidator. Используются in-memory моки OrderManager."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test")
os.environ.setdefault("REDIS_URL", "redis://localhost")
os.environ.setdefault("WEB3_RPC_URL", "http://localhost")
os.environ.setdefault("CHAIN_ID", "31337")
os.environ.setdefault("CTF_ADDRESS", "0x0000000000000000000000000000000000000001")
os.environ.setdefault("EXCHANGE_ADDRESS", "0x0000000000000000000000000000000000000002")
os.environ.setdefault("USDC_ADDRESS", "0x0000000000000000000000000000000000000003")
os.environ.setdefault(
    "OPERATOR_PRIVATE_KEY",
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
)
os.environ.setdefault(
    "ADMIN_PRIVATE_KEY",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
)

import pytest  # noqa: E402

from app.models.schemas import (  # noqa: E402
    MarketRecord,
    OrderRecord,
    OrderStatus,
    OrderType,
    Side,
    SignedOrder,
)
from app.services.order_validator import OrderValidator  # noqa: E402


# ============================================================
# Минимальный mock OrderManager для тестов validator
# ============================================================


class MockOrderManager:
    def __init__(self, market: MarketRecord, orders_by_token_side: dict | None = None) -> None:
        self._market = market
        self._orders = orders_by_token_side or {}

    async def get_market(self, market_id: str) -> MarketRecord | None:
        return self._market if market_id == self._market.market_id else None

    async def get_orders_for_token(self, token_id: str, side: Side, limit: int = 200) -> list[OrderRecord]:
        return self._orders.get((token_id, side), [])


def _make_market() -> MarketRecord:
    return MarketRecord(
        market_id="mkt_test",
        condition_id="0x" + "11" * 32,
        question="Test?",
        creator="0x0000000000000000000000000000000000000000",
        yes_token_id="0x" + "aa" * 32,
        no_token_id="0x" + "bb" * 32,
        yes_price=500_000,
        no_price=500_000,
        volume_24h=0,
        created_at=0,
        resolved=False,
    )


def _make_order(side: Side, price: int, remaining: int, token_id: str) -> OrderRecord:
    return OrderRecord(
        order_id=f"ord_{price}_{remaining}",
        order_hash="0x" + "00" * 32,
        maker="0x0000000000000000000000000000000000000001",
        market_id="mkt_test",
        condition_id="0x" + "11" * 32,
        token_id=token_id,
        outcome=0,
        side=side,
        price=price,
        size=remaining,
        filled_size=0,
        remaining_size=remaining,
        status=OrderStatus.OPEN,
        salt=1,
        maker_amount=remaining if side == Side.SELL else (remaining * price) // 1_000_000,
        taker_amount=(remaining * price) // 1_000_000 if side == Side.SELL else remaining,
        expiration=2_000_000_000,
        nonce=0,
        signature="0x" + "00" * 65,
        created_at=0,
        updated_at=0,
    )


def _signed(maker: str = "0x0000000000000000000000000000000000000002") -> SignedOrder:
    return SignedOrder(
        salt=1,
        maker=maker,
        token_id="0x" + "aa" * 32,
        maker_amount=10_000_000,
        taker_amount=20_000_000,
        side=Side.BUY,
        expiration=2_000_000_000,
        nonce=0,
        signature="0x" + "00" * 65,
    )


# ============================================================
# Tests
# ============================================================


@pytest.mark.asyncio
async def test_gtc_passes_without_checks() -> None:
    market = _make_market()
    om = MockOrderManager(market)
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.GTC,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert result.ok
    assert result.fillable_size == 20_000_000


@pytest.mark.asyncio
async def test_post_only_passes_when_no_opposite() -> None:
    market = _make_market()
    om = MockOrderManager(market)
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.POST_ONLY,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert result.ok


@pytest.mark.asyncio
async def test_post_only_rejected_when_buy_crosses_ask() -> None:
    market = _make_market()
    # На стороне ASK есть ордер по цене 400_000 (lower than buy 500_000 — кросс)
    asks = [_make_order(Side.SELL, 400_000, 5_000_000, market.yes_token_id)]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.POST_ONLY,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert not result.ok
    assert "POST_ONLY" in (result.reason or "")


@pytest.mark.asyncio
async def test_post_only_passes_when_buy_below_ask() -> None:
    market = _make_market()
    asks = [_make_order(Side.SELL, 600_000, 5_000_000, market.yes_token_id)]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.POST_ONLY,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert result.ok


@pytest.mark.asyncio
async def test_fok_rejected_when_insufficient_liquidity() -> None:
    market = _make_market()
    # ASK имеет только 5M tokens, BUY хочет 20M — FOK не пройдёт
    asks = [_make_order(Side.SELL, 400_000, 5_000_000, market.yes_token_id)]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.FOK,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert not result.ok
    assert "FOK" in (result.reason or "")


@pytest.mark.asyncio
async def test_fok_passes_with_enough_liquidity() -> None:
    market = _make_market()
    # Достаточно ликвидности
    asks = [
        _make_order(Side.SELL, 400_000, 10_000_000, market.yes_token_id),
        _make_order(Side.SELL, 450_000, 15_000_000, market.yes_token_id),
    ]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.FOK,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert result.ok


@pytest.mark.asyncio
async def test_ioc_partial_fill() -> None:
    market = _make_market()
    asks = [_make_order(Side.SELL, 400_000, 5_000_000, market.yes_token_id)]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.IOC,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert result.ok
    # Заполнится только 5M, не 20M
    assert result.fillable_size == 5_000_000


@pytest.mark.asyncio
async def test_ioc_no_liquidity_rejected() -> None:
    market = _make_market()
    om = MockOrderManager(market)
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.IOC,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=500_000,
        signed_order=_signed(),
    )
    assert not result.ok


@pytest.mark.asyncio
async def test_market_rejected_when_infeasible() -> None:
    market = _make_market()
    # Мало ликвидности — MARKET должен зарежектиться
    asks = [_make_order(Side.SELL, 400_000, 5_000_000, market.yes_token_id)]
    om = MockOrderManager(market, {(market.yes_token_id, Side.SELL): asks})
    validator = OrderValidator(om)

    result = await validator.validate(
        order_type=OrderType.MARKET,
        market_id="mkt_test",
        outcome=0,
        side=Side.BUY,
        size=20_000_000,
        limit_price=0,
        signed_order=_signed(),
    )
    assert not result.ok
