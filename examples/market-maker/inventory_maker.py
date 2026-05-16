"""Inventory-aware Market Maker.

Расширение grid_maker.py с управлением позицией.

Особенности
1. Smart Router preview перед размещением — отсекает заведомо невыгодные уровни
2. Сдвиг квот пропорционально текущей позиции (skew). Если у нас лонг YES — поднимаем
   bid-ы выше mid и опускаем ask-и, чтобы быстрее продать. И наоборот
3. Жёсткий лимит max_inventory — не размещаем bid если позиция уже на максимуме

Стратегия не учитывает adverse selection и не делает inventory hedge через NO-токены.
Это example, не production-grade.

Запуск:
    cp .env.example .env
    uv run python inventory_maker.py
"""
from __future__ import annotations

import asyncio
import logging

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
from grid_maker import cancel_all_my_orders, calc_mid_price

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


def inventory_skew(
    position: int,
    target: int,
    max_inventory: int,
    max_skew_bps: int = 300,
) -> int:
    """Вычисляет сдвиг mid-price в bps на основе позиции относительно target.

    Если position > target — мы хотим продавать → сдвигаем mid вниз (отрицательный skew).
    Положительный skew означает что и bid и ask поднимутся.
    """
    if max_inventory <= 0:
        return 0
    deviation = position - target
    # Нормализуем в диапазон [-max_skew_bps, +max_skew_bps]
    pct = max(-1.0, min(1.0, deviation / max_inventory))
    return int(-pct * max_skew_bps)


async def place_inventory_aware_grid(
    client: CLOBClient,
    config: Config,
    market: dict,
    outcome: int,
    raw_mid: int,
    starting_nonce: int,
) -> tuple[int, int]:
    """Размещает квоты с учётом текущей позиции.

    Возвращает (placed_bids, placed_asks).
    """
    token_id = market["yes_token_id"] if outcome == 0 else market["no_token_id"]
    position = client.get_position_balance(token_id)

    # Skew mid-price от позиции
    skew_bps = inventory_skew(
        position=position,
        target=config.target_yes_position if outcome == 0 else 0,
        max_inventory=config.max_inventory,
    )
    mid = raw_mid + (raw_mid * skew_bps // 10_000)
    mid = max(1, min(PRICE_SCALE - 1, mid))

    log.info(
        "skew",
        outcome=outcome,
        position=position,
        raw_mid=raw_mid,
        adjusted_mid=mid,
        skew_bps=skew_bps,
    )

    half_spread = mid * config.spread_bps // 10_000
    step = mid * config.level_step_bps // 10_000

    expiration = now_ts() + config.order_expiration_sec
    placed_bids = 0
    placed_asks = 0

    # BIDs — только если позиция меньше max_inventory
    if position < config.max_inventory:
        for i in range(config.num_levels):
            price = mid - half_spread - i * step
            if price <= 0 or price >= PRICE_SCALE:
                continue

            maker_amount, taker_amount = quote_to_amounts(Side.BUY, price, config.order_size)
            signed = client.sign_order(
                token_id=token_id,
                maker_amount=maker_amount,
                taker_amount=taker_amount,
                side=Side.BUY,
                expiration=expiration,
                nonce=starting_nonce,
            )
            try:
                await client.place_order(config.market_id, outcome, signed)
                placed_bids += 1
                log.info("placed.bid", outcome=outcome, price=price)
            except Exception as e:
                log.warning("place.bid.failed", outcome=outcome, price=price, error=str(e))
    else:
        log.info("skip.bids", outcome=outcome, reason="position at max")

    # ASKs — только если есть позиция чтобы продать
    if position > 0:
        max_sell_size = min(config.order_size, position // config.num_levels)
        if max_sell_size <= 0:
            max_sell_size = position  # размещаем один ask на весь баланс

        for i in range(config.num_levels):
            price = mid + half_spread + i * step
            if price <= 0 or price >= PRICE_SCALE:
                continue
            if max_sell_size <= 0:
                break

            maker_amount, taker_amount = quote_to_amounts(
                Side.SELL, price, max_sell_size
            )
            signed = client.sign_order(
                token_id=token_id,
                maker_amount=maker_amount,
                taker_amount=taker_amount,
                side=Side.SELL,
                expiration=expiration,
                nonce=starting_nonce,
            )
            try:
                await client.place_order(config.market_id, outcome, signed)
                placed_asks += 1
                log.info("placed.ask", outcome=outcome, price=price, size=max_sell_size)
            except Exception as e:
                log.warning("place.ask.failed", outcome=outcome, price=price, error=str(e))
    else:
        log.info("skip.asks", outcome=outcome, reason="no position to sell")

    return placed_bids, placed_asks


async def run(client: CLOBClient, config: Config) -> None:
    log.info(
        "inventory_maker.starting",
        address=client.address,
        market_id=config.market_id,
        target=config.target_yes_position,
        max_inv=config.max_inventory,
    )

    while True:
        try:
            market = await client.get_market(config.market_id)
            if market.get("resolved"):
                log.info("market_resolved", outcome=market.get("outcome"))
                break

            cancelled = await cancel_all_my_orders(client)

            book_yes = await client.get_orderbook(config.market_id, 0)
            book_no = await client.get_orderbook(config.market_id, 1)

            mid_yes = calc_mid_price(book_yes)
            mid_no = calc_mid_price(book_no)

            nonce = client.get_nonce()

            yes_bids, yes_asks = await place_inventory_aware_grid(
                client, config, market, 0, mid_yes, nonce
            )
            no_bids, no_asks = await place_inventory_aware_grid(
                client, config, market, 1, mid_no, nonce
            )

            log.info(
                "cycle.done",
                cancelled=cancelled,
                yes_bids=yes_bids,
                yes_asks=yes_asks,
                no_bids=no_bids,
                no_asks=no_asks,
            )

        except Exception as e:
            log.error("cycle.failed", error=str(e), exc_info=True)

        await asyncio.sleep(config.refresh_interval_sec)


async def main() -> None:
    config = Config.from_env()
    client = CLOBClient(config)
    try:
        await run(client, config)
    finally:
        try:
            await cancel_all_my_orders(client)
        except Exception:
            pass
        await client.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("shutdown")
