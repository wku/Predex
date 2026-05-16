"""Pricing utilities. Портирован из server/src/utils/pricing.ts."""
from __future__ import annotations

import msgspec

from app.models.schemas import PRICE_SCALE

MID_PRICE_SPREAD_THRESHOLD = 100_000  # 0.10 USDC


class PriceUpdate(msgspec.Struct, frozen=True, kw_only=True):
    best_bid: int | None = None
    best_ask: int | None = None
    last_trade_price: int | None = None
    current_yes_price: int | None = None


def derive_yes_no_prices(update: PriceUpdate) -> tuple[int, int]:
    """Вычислить yes_price и no_price из лучших bid/ask, trade price, текущей цены.

    Правила:
    1. Если spread между bid и ask узкий (<= MID_PRICE_SPREAD_THRESHOLD) — midpoint
    2. Иначе если есть last_trade_price — он
    3. Иначе — best_bid (или best_ask, или текущая, в порядке убывания приоритета)
    """
    yes = update.current_yes_price if update.current_yes_price is not None else PRICE_SCALE // 2

    if update.best_bid is not None and update.best_ask is not None:
        spread = abs(update.best_ask - update.best_bid)
        if spread <= MID_PRICE_SPREAD_THRESHOLD:
            yes = (update.best_bid + update.best_ask) // 2
        elif update.last_trade_price is not None:
            yes = update.last_trade_price
        else:
            yes = update.best_bid
    elif update.best_bid is not None:
        yes = update.best_bid
    elif update.best_ask is not None:
        yes = update.best_ask
    elif update.last_trade_price is not None:
        yes = update.last_trade_price

    yes = max(0, min(PRICE_SCALE, yes))
    no = max(0, PRICE_SCALE - yes)
    return yes, no
