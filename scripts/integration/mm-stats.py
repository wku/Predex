"""Собирает статистику торговли по всем акторам напрямую из БД.

Источник истины — таблицы orders и trades. Для каждого участника считаем
  - сколько ордеров разместил (по статусу)
  - сколько исполнилось (filled / partially_filled)
  - сколько USDC получил с продаж токенов
  - сколько USDC потратил на покупки токенов
  - сколько токенов в позиции на конец

Это даёт честную картину: market maker не должен иметь P&L = 0, его
прибыль / убыток складывается из спреда между BID и ASK fill'ами минус
inventory exposure на момент резолва.

Выход .local-state/trading-stats.json
"""

import asyncio
import json
import os
import sys
from pathlib import Path

STATE_DIR = Path(__file__).resolve().parents[2] / ".local-state"
PRICE_SCALE = 1_000_000

# asyncpg импортируем здесь чтобы не плодить deps в скрипте если запускается
# без БД (например на CI без postgres). Запуск этого файла предполагает что
# инфраструктура поднята через docker compose как делает setup-local.sh.
import asyncpg


SIDE_BUY = 0
SIDE_SELL = 1

STATUS_LABELS = {
    "OPEN": "open",
    "PARTIALLY_FILLED": "partial",
    "FILLED": "filled",
    "CANCELLED": "cancelled",
    "EXPIRED": "expired",
}


async def main() -> None:
    dsn = os.environ.get(
        "DATABASE_URL",
        "postgresql://ctf:ctf@localhost:5432/ctf_clob",
    )
    # SQLAlchemy формат → asyncpg
    if dsn.startswith("postgresql+asyncpg://"):
        dsn = dsn.replace("postgresql+asyncpg://", "postgresql://")

    actors = json.loads((STATE_DIR / "integration-actors.json").read_text())
    markets = json.loads((STATE_DIR / "demo-markets.json").read_text())

    # Карта token_id → (market_id, outcome) для разбора по рынкам
    token_map: dict[str, tuple[str, int]] = {}
    for m in markets:
        token_map[m["yes_token_id"].lower()] = (m["market_id"], 0)
        token_map[m["no_token_id"].lower()] = (m["market_id"], 1)

    conn = await asyncpg.connect(dsn)
    try:
        # Глобальная диагностика — все ордера и все trade'ы в системе.
        # Помогает увидеть была ли вообще mэтчинг-активность.
        all_orders = await conn.fetch(
            """
            SELECT order_id, maker, token_id, side, price, size, filled_size,
                   status, created_at
            FROM orders
            ORDER BY created_at ASC
            """
        )
        all_trades = await conn.fetch(
            """
            SELECT trade_id, market_id, maker, taker, token_id, price, size, kind, timestamp, settled, tx_hash
            FROM trades
            ORDER BY timestamp ASC
            """
        )

        diag = {
            "total_orders_in_db": len(all_orders),
            "total_trades_in_db": len(all_trades),
            "trades_settled_on_chain": sum(1 for t in all_trades if t["settled"]),
            "trades_with_tx_hash": sum(1 for t in all_trades if t["tx_hash"]),
            "orders_by_status_global": {},
            "orders_by_side_global": {SIDE_BUY: 0, SIDE_SELL: 0},
            "trades_by_kind_global": {},
        }
        for o in all_orders:
            diag["orders_by_status_global"][o["status"]] = (
                diag["orders_by_status_global"].get(o["status"], 0) + 1
            )
            diag["orders_by_side_global"][o["side"]] = (
                diag["orders_by_side_global"].get(o["side"], 0) + 1
            )
        for t in all_trades:
            diag["trades_by_kind_global"][t["kind"]] = (
                diag["trades_by_kind_global"].get(t["kind"], 0) + 1
            )

        result: dict[str, dict] = {"_diagnostics": diag}
        for actor in actors:
            # Platform (fee receiver) и ExternalReceiver не торгуют — пропускаем
            # сбор статистики по ордерам и trade'ам. Их баланс виден через snapshot.
            if actor["role"] in ("ExternalReceiver", "Platform"):
                continue
            addr = actor["address"].lower()

            # Все ордера актора
            order_rows = await conn.fetch(
                """
                SELECT order_id, token_id, side, price, size, filled_size, status
                FROM orders
                WHERE LOWER(maker) = $1
                """,
                addr,
            )

            status_counts = {v: 0 for v in STATUS_LABELS.values()}
            total_placed = len(order_rows)
            total_volume_offered_usdc = 0  # сколько USDC notional бот пытался разместить
            for o in order_rows:
                label = STATUS_LABELS.get(o["status"], "other")
                status_counts[label] = status_counts.get(label, 0) + 1
                total_volume_offered_usdc += (o["size"] * o["price"]) // PRICE_SCALE

            # Все trade'ы где актор был maker или taker
            trade_rows = await conn.fetch(
                """
                SELECT t.trade_id, t.token_id, t.maker, t.taker,
                       t.maker_order_id, t.taker_order_id, t.price, t.size, t.kind,
                       om.side AS maker_side, ot.side AS taker_side
                FROM trades t
                LEFT JOIN orders om ON om.order_id = t.maker_order_id
                LEFT JOIN orders ot ON ot.order_id = t.taker_order_id
                WHERE LOWER(t.maker) = $1 OR LOWER(t.taker) = $1
                ORDER BY t.timestamp ASC
                """,
                addr,
            )

            usdc_in = 0       # получил USDC от продажи токенов
            usdc_out = 0      # потратил USDC на покупку токенов
            tokens_bought = {}  # token_id → tokens
            tokens_sold = {}    # token_id → tokens
            per_market_trades: dict[str, int] = {}

            for t in trade_rows:
                is_maker = t["maker"].lower() == addr
                # Определяем сторону актора в этой сделке
                my_side = t["maker_side"] if is_maker else t["taker_side"]
                notional = (t["size"] * t["price"]) // PRICE_SCALE
                tk = t["token_id"].lower()

                if my_side == SIDE_BUY:
                    usdc_out += notional
                    tokens_bought[tk] = tokens_bought.get(tk, 0) + t["size"]
                else:
                    usdc_in += notional
                    tokens_sold[tk] = tokens_sold.get(tk, 0) + t["size"]

                mid = token_map.get(tk, ("unknown", -1))[0]
                per_market_trades[mid] = per_market_trades.get(mid, 0) + 1

            result[actor["role"]] = {
                "address": actor["address"],
                "orders_placed_total": total_placed,
                "orders_by_status": status_counts,
                "orders_notional_offered_usdc": total_volume_offered_usdc,
                "trades_count": len(trade_rows),
                "trades_per_market": per_market_trades,
                "usdc_received_from_sells": usdc_in,
                "usdc_spent_on_buys": usdc_out,
                "usdc_net_from_trading": usdc_in - usdc_out,
                "tokens_bought_by_id": tokens_bought,
                "tokens_sold_by_id": tokens_sold,
            }

    finally:
        await conn.close()

    (STATE_DIR / "trading-stats.json").write_text(json.dumps(result, indent=2))
    print(f"  trading-stats.json saved ({len(result)} actors)")


if __name__ == "__main__":
    asyncio.run(main())
