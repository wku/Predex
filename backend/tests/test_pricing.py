"""Тесты pricing.py."""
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

from app.utils.pricing import PriceUpdate, derive_yes_no_prices  # noqa: E402


def test_midpoint_when_spread_narrow() -> None:
    yes, no = derive_yes_no_prices(PriceUpdate(best_bid=600_000, best_ask=620_000))
    assert yes == 610_000
    assert no == 390_000


def test_last_trade_when_spread_wide() -> None:
    yes, no = derive_yes_no_prices(
        PriceUpdate(best_bid=300_000, best_ask=700_000, last_trade_price=500_000)
    )
    assert yes == 500_000
    assert no == 500_000


def test_only_bid() -> None:
    yes, no = derive_yes_no_prices(PriceUpdate(best_bid=400_000))
    assert yes == 400_000
    assert no == 600_000


def test_only_ask() -> None:
    yes, no = derive_yes_no_prices(PriceUpdate(best_ask=750_000))
    assert yes == 750_000
    assert no == 250_000


def test_no_data_returns_default() -> None:
    yes, no = derive_yes_no_prices(PriceUpdate())
    assert yes == 500_000  # PRICE_SCALE / 2
    assert no == 500_000


def test_sum_always_equals_scale() -> None:
    for bid, ask in [(100_000, 200_000), (450_000, 460_000), (900_000, 950_000)]:
        yes, no = derive_yes_no_prices(PriceUpdate(best_bid=bid, best_ask=ask))
        assert yes + no == 1_000_000
