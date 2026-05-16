"""Simple Grid Market Maker.

Котирует обе стороны (YES и NO) с заданным спредом вокруг mid-price.
При каждой итерации
  1. Отменяет все старые ордера
  2. Получает текущий orderbook
  3. Рассчитывает mid-price (если стакана нет — использует 0.5)
  4. Размещает num_levels BID-ов и ASK-ов с интервалом level_step_bps

Логика очень простая, не учитывает inventory. Подходит для первого знакомства.

Запуск:
    cp .env.example .env
    # заполнить EXCHANGE_ADDRESS, CTF_ADDRESS, USDC_ADDRESS, MARKET_ID, MAKER_PRIVATE_KEY
    uv run python grid_maker.py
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


def calc_mid_price(orderbook: dict) -> int:
    """Вычисляет mid-price из orderbook. Возвращает 0.5 (500_000) если стакана нет."""
    bids = orderbook.get("bids", [])
    asks = orderbook.get("asks", [])
    if bids and asks:
        return (bids[0]["price"] + asks[0]["price"]) // 2
    if bids:
        return bids[0]["price"]
    if asks:
        return asks[0]["price"]
    return PRICE_SCALE // 2


async def cancel_all_my_orders(client: CLOBClient) -> int:
    """Отменяет все активные ордера maker'а через API."""
    orders = await client.get_my_orders()
    cancelled = 0
    for o in orders:
        if o["status"] in ("OPEN", "PARTIALLY_FILLED"):
            try:
                if await client.cancel_order(o["order_id"]):
                    cancelled += 1
            except Exception as e:
                log.warning("cancel.failed", order_id=o["order_id"], error=str(e))
    return cancelled


async def place_grid_for_outcome(
    client: CLOBClient,
    config: Config,
    market: dict,
    outcome: int,
    mid_price: int,
    starting_nonce: int,
) -> int:
    """Размещает num_levels BID-ов и ASK-ов для одного outcome.

    Возвращает количество успешно размещённых ордеров.
    Если outcome=YES, mid_price это цена YES. Если outcome=NO — цена NO.
    """
    token_id = market["yes_token_id"] if outcome == 0 else market["no_token_id"]
    placed = 0
    nonce = starting_nonce
    expiration = client.get_chain_time() + config.order_expiration_sec

    half_spread = mid_price * config.spread_bps // 10_000
    step = mid_price * config.level_step_bps // 10_000

    # BIDs: ниже mid
    for i in range(config.num_levels):
        price = mid_price - half_spread - i * step
        if price <= 0 or price >= PRICE_SCALE:
            continue

        maker_amount, taker_amount = quote_to_amounts(Side.BUY, price, config.order_size)

        signed = client.sign_order(
            token_id=token_id,
            maker_amount=maker_amount,
            taker_amount=taker_amount,
            side=Side.BUY,
            expiration=expiration,
            nonce=nonce,
        )
        try:
            await client.place_order(config.market_id, outcome, signed)
            placed += 1
            log.info("placed.bid", outcome=outcome, price=price, size=config.order_size)
        except Exception as e:
            log.warning("place.bid.failed", outcome=outcome, price=price, error=str(e))

    # ASKs: выше mid
    for i in range(config.num_levels):
        price = mid_price + half_spread + i * step
        if price <= 0 or price >= PRICE_SCALE:
            continue

        maker_amount, taker_amount = quote_to_amounts(Side.SELL, price, config.order_size)

        signed = client.sign_order(
            token_id=token_id,
            maker_amount=maker_amount,
            taker_amount=taker_amount,
            side=Side.SELL,
            expiration=expiration,
            nonce=nonce,
        )
        try:
            await client.place_order(config.market_id, outcome, signed)
            placed += 1
            log.info("placed.ask", outcome=outcome, price=price, size=config.order_size)
        except Exception as e:
            log.warning("place.ask.failed", outcome=outcome, price=price, error=str(e))

    return placed


async def run(client: CLOBClient, config: Config) -> None:
    log.info("grid_maker.starting", address=client.address, market_id=config.market_id)

    # Sanity check балансов
    usdc_bal = client.get_usdc_balance()
    usdc_alw = client.get_usdc_allowance()
    log.info("balances", usdc=usdc_bal, allowance=usdc_alw)
    if usdc_alw < config.order_size * config.num_levels * 2:
        log.warning(
            "low_allowance",
            current=usdc_alw,
            recommended=config.order_size * config.num_levels * 2,
        )

    while True:
        try:
            market = await client.get_market(config.market_id)
            if market.get("resolved"):
                log.info("market_resolved", outcome=market.get("outcome"))
                break

            cancelled = await cancel_all_my_orders(client)
            log.info("cycle.start", cancelled=cancelled)

            # YES outcome
            book_yes = await client.get_orderbook(config.market_id, 0)
            mid_yes = calc_mid_price(book_yes)

            # NO outcome (опционально — для full coverage)
            book_no = await client.get_orderbook(config.market_id, 1)
            mid_no = calc_mid_price(book_no)

            nonce = client.get_nonce()
            placed_yes = await place_grid_for_outcome(
                client, config, market, outcome=0, mid_price=mid_yes, starting_nonce=nonce
            )
            placed_no = await place_grid_for_outcome(
                client, config, market, outcome=1, mid_price=mid_no, starting_nonce=nonce
            )
            log.info("cycle.done", placed_yes=placed_yes, placed_no=placed_no)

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
