"""Taker Bot — простой агрессор.

Раз в N секунд берёт случайную сторону (YES BUY или YES SELL) и размещает ордер
который кроссит лучшую противоположную котировку. Используется для тестирования
что market maker bot правильно отрабатывает филлы.

Если рынок пустой — не делает ничего.

Запуск:
    cp .env.example .env  (с TAKER_PRIVATE_KEY вместо MAKER_PRIVATE_KEY если нужно)
    uv run python taker_bot.py
"""
from __future__ import annotations

import asyncio
import logging
import random

import structlog
from dotenv import load_dotenv

from clob_client import (
    PRICE_SCALE,
    CLOBClient,
    Config,
    Side,
    now_ts,
    quote_to_amounts,
)

load_dotenv()
logging.basicConfig(level=logging.INFO)
structlog.configure(
    processors=[
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer(),
    ],
)
log = structlog.get_logger()


async def take_one(client: CLOBClient, config: Config) -> bool:
    """Размещает один агрессивный ордер. Возвращает True если получилось."""
    market = await client.get_market(config.market_id)
    if market.get("resolved"):
        return False

    outcome = random.choice([0, 1])
    side = random.choice([Side.BUY, Side.SELL])
    token_id = market["yes_token_id"] if outcome == 0 else market["no_token_id"]

    book = await client.get_orderbook(config.market_id, outcome)
    # BUY кроссит ask, SELL кроссит bid
    opposite_levels = book["asks"] if side == Side.BUY else book["bids"]
    if not opposite_levels:
        log.info("no_liquidity", outcome=outcome, side=int(side))
        return False

    # Размещаем по best opposite price (кроссим первый уровень)
    target_price = opposite_levels[0]["price"]
    target_size = min(opposite_levels[0]["size"], config.order_size)

    # Для BUY ставим limit price чуть выше, для SELL — чуть ниже, чтобы гарантированно кроссить
    if side == Side.BUY:
        price = min(PRICE_SCALE - 1, target_price + 1000)
    else:
        price = max(1, target_price - 1000)

    maker_amount, taker_amount = quote_to_amounts(side, price, target_size)
    nonce = client.get_nonce()
    expiration = now_ts() + 60

    signed = client.sign_order(
        token_id=token_id,
        maker_amount=maker_amount,
        taker_amount=taker_amount,
        side=side,
        expiration=expiration,
        nonce=nonce,
    )
    try:
        result = await client.place_order(config.market_id, outcome, signed)
        log.info(
            "taker.placed",
            outcome=outcome,
            side=int(side),
            price=price,
            size=target_size,
            order_id=result.get("order_id"),
        )
        return True
    except Exception as e:
        log.warning("taker.failed", error=str(e))
        return False


async def run(client: CLOBClient, config: Config) -> None:
    log.info("taker_bot.starting", address=client.address)
    while True:
        try:
            await take_one(client, config)
        except Exception as e:
            log.error("take.failed", error=str(e))
        # Случайный интервал 5-15 секунд
        await asyncio.sleep(random.uniform(5, 15))


async def main() -> None:
    config = Config.from_env()
    client = CLOBClient(config)
    try:
        await run(client, config)
    finally:
        await client.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("shutdown")
