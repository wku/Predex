"""Интеграционный тест: один юзер размещает случайные limit ордера на 4 рынках.

Запуск из integration-test.sh:
    USER_ROLE=User1 USER_PK=0x... API_BASE_URL=... WEB3_RPC_URL=... \
    CHAIN_ID=31337 EXCHANGE_ADDRESS=0x... CTF_ADDRESS=0x... USDC_ADDRESS=0x... \
    python user_trade.py

Поведение:
  - Для каждого из 4 рынков случайно выбирает 1..3 сделки.
  - Каждая сделка: random side (BUY/SELL), random outcome (YES/NO), random size (1..20 токенов).
  - Цена = best opposite price из стакана ± small jitter. Если стакан пуст по нужной стороне — пропуск.
  - Журналирует каждое действие в .local-state/trade-journal-<role>.jsonl

Лимит-ордер не гарантирует fill. Это намеренно — тест на UI лимитной торговли,
а не на инструмент гарантированного исполнения.
"""

import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path

# Импортируем локальный clob_client
sys.path.insert(0, str(Path(__file__).parent))
from clob_client import CLOBClient, Config, Side, PRICE_SCALE


STATE_DIR = Path(__file__).resolve().parents[2] / ".local-state"


async def fetch_markets(client: CLOBClient) -> list[dict]:
    """Читает 4 рынка из demo-markets.json."""
    return json.loads((STATE_DIR / "demo-markets.json").read_text())


async def fetch_best_price(client: CLOBClient, market_id: str, outcome: int, side: Side) -> int | None:
    """Возвращает лучшую цену с противоположной стороны стакана.

    Если я BUY — нужна best ask (минимальная sell цена).
    Если я SELL — нужна best bid (максимальная buy цена).
    """
    book = await client.get_orderbook(market_id, outcome)
    if side == Side.BUY:
        asks = book.get("asks", [])
        if not asks:
            return None
        # Best ask = lowest sell price (asks от лучшей к худшей по умолчанию или нет — берём min)
        return min(int(a["price"]) for a in asks)
    else:
        bids = book.get("bids", [])
        if not bids:
            return None
        return max(int(b["price"]) for b in bids)


async def place_one_trade(client: CLOBClient, market: dict, journal: list, role: str) -> None:
    """Одна случайная сделка на одном рынке."""
    outcome = random.choice([0, 1])  # 0=YES, 1=NO
    side = random.choice([Side.BUY, Side.SELL])
    size_tokens = random.randint(1, 20)
    size_units = size_tokens * 1_000_000  # 6 decimals для токена

    # При пустом стакане ждём и пробуем ещё. MM может быть в фазе refresh
    # (cancel → place), окно пустого стакана короткое — 1-2 секунды. Ретраи
    # с задержкой устраняют флакающее skip:empty_book.
    best = None
    for _attempt in range(5):
        best = await fetch_best_price(client, market["market_id"], outcome, side)
        if best is not None:
            break
        await asyncio.sleep(1.0)
    if best is None:
        journal.append({
            "ts": int(time.time() * 1000),
            "role": role,
            "market_id": market["market_id"],
            "outcome": outcome,
            "side": side.name,
            "size": size_units,
            "result": "skip:empty_book",
        })
        return

    # Jitter относительно best opposite price. Симметрично для BUY и SELL.
    # ±200 bps (±2%) — этого хватает чтобы при spread MM 250 bps юзер регулярно
    # пересекал стакан (нужно >125 bps в нужную сторону).
    jitter_bps = random.randint(-200, 200)
    if side == Side.SELL:
        jitter_bps = -jitter_bps
    price = max(1, min(PRICE_SCALE - 1, best + (best * jitter_bps) // 10000))

    # Получаем nonce on-chain для подписи
    nonce = client.get_nonce()

    token_id = market["yes_token_id"] if outcome == 0 else market["no_token_id"]

    # makerAmount / takerAmount согласно стороне
    if side == Side.BUY:
        # Maker отдаёт USDC, получает токены
        maker_amount = (size_units * price) // PRICE_SCALE
        taker_amount = size_units
    else:
        # Maker отдаёт токены, получает USDC
        maker_amount = size_units
        taker_amount = (size_units * price) // PRICE_SCALE

    expiration = client.get_chain_time() + 3600  # 60 минут от on-chain времени

    try:
        signed = client.sign_order(
            token_id=token_id,
            maker_amount=maker_amount,
            taker_amount=taker_amount,
            side=side,
            expiration=expiration,
            nonce=nonce,
        )
        resp = await client.place_order(market["market_id"], outcome, signed)
        journal.append({
            "ts": int(time.time() * 1000),
            "role": role,
            "market_id": market["market_id"],
            "outcome": outcome,
            "side": side.name,
            "price": price,
            "size": size_units,
            "result": "placed",
            "order_id": resp.get("order_id"),
        })
        print(f"  {role} · {market['question'][:35]:35} · {side.name:4} {'YES' if outcome == 0 else 'NO '} · {size_tokens:3}t @ ${price/PRICE_SCALE:.3f}")
    except Exception as e:
        journal.append({
            "ts": int(time.time() * 1000),
            "role": role,
            "market_id": market["market_id"],
            "outcome": outcome,
            "side": side.name,
            "price": price,
            "size": size_units,
            "result": f"error:{type(e).__name__}",
            "error_detail": str(e)[:300],
        })


async def main() -> None:
    role = os.environ["USER_ROLE"]
    user_pk = os.environ["USER_PK"]
    # Каждый юзер получает уникальное зерно от хеша своей роли + опц. global seed.
    # Это даёт разнообразие распределения сторон/размеров между User1..4.
    import hashlib
    base_seed = int(os.environ.get("RANDOM_SEED", str(int(time.time()))))
    role_hash = int(hashlib.sha256(role.encode()).hexdigest()[:8], 16)
    random.seed(base_seed ^ role_hash)

    # CLOBClient ждёт MARKET_ID, но он нам не нужен — переопределим
    os.environ.setdefault("MARKET_ID", "placeholder")
    os.environ["MAKER_PRIVATE_KEY"] = user_pk

    config = Config.from_env()
    client = CLOBClient(config)

    markets = await fetch_markets(client)
    journal: list = []

    print(f"\n[{role}] trading on {len(markets)} markets")
    for market in markets:
        n_trades = random.randint(1, 3)
        for _ in range(n_trades):
            await place_one_trade(client, market, journal, role)
            await asyncio.sleep(0.15)  # лёгкий троттлинг для бэка

    journal_path = STATE_DIR / f"trade-journal-{role}.jsonl"
    with journal_path.open("w") as f:
        for rec in journal:
            f.write(json.dumps(rec) + "\n")

    placed = sum(1 for r in journal if r["result"] == "placed")
    errors = sum(1 for r in journal if r["result"].startswith("error"))
    skipped = sum(1 for r in journal if r["result"].startswith("skip"))
    print(f"[{role}] done: {placed} placed · {errors} errors · {skipped} skipped (journal → {journal_path.name})")

    await client.http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
