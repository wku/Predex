# Market Maker Bot Examples

Три примера автоматизированной торговли через CTF CLOB API. Все на Python 3.13.

## Примеры

### `grid_maker.py` — простой grid maker

Размещает `num_levels` BID-ов и ASK-ов вокруг mid-price с фиксированным спредом. Идеально для первого знакомства с API. Не учитывает текущую позицию.

### `inventory_maker.py` — inventory-aware maker

Расширяет grid maker
1. Сдвигает квоты пропорционально текущей позиции (skew). Длинная позиция → ask дешевле, bid дешевле — стимул продавать
2. Жёсткий лимит `max_inventory` — не размещает bid если уже на максимуме
3. ASK размещаются только если есть position для продажи

### `taker_bot.py` — taker для тестирования

Раз в 5-15 секунд берёт случайный outcome и сторону, размещает агрессивный ордер кроссящий лучший противоположный уровень. Используется для генерации трейдов когда market maker bot уже котирует.

## Установка

```bash
cd examples/market-maker
uv sync   # или: pip install -e .
```

## Подготовка

Прежде чем запустить bot

1. **Контракты задеплоены** (см. `contracts/README.md`)
2. **Backend запущен** (см. `backend/README.md`)
3. **Создан рынок** через `POST /api/markets`
4. **На кошельке maker'а есть USDC** (можно заминтить через MockUSDC.mint на локалке)
5. **USDC одобрены на Exchange**

Пример approve локально

```bash
cd ../../contracts
npx hardhat console --network localhost

> const usdc = await ethers.getContractAt("MockUSDC", "<USDC_ADDRESS>")
> await usdc.mint("<MAKER_ADDRESS>", ethers.parseUnits("10000", 6))
> const maker = await ethers.getSigner("<MAKER_ADDRESS>")
> await usdc.connect(maker).approve("<EXCHANGE_ADDRESS>", ethers.MaxUint256)
```

Если maker должен ещё и SELL position tokens — сначала split

```bash
> const ctf = await ethers.getContractAt("ConditionalTokens", "<CTF_ADDRESS>")
> await usdc.connect(maker).approve("<CTF_ADDRESS>", ethers.MaxUint256)
> await ctf.connect(maker).splitPosition("<CONDITION_ID>", ethers.parseUnits("1000", 6))
```

## Запуск

```bash
cp .env.example .env
# заполнить EXCHANGE_ADDRESS, CTF_ADDRESS, USDC_ADDRESS, MARKET_ID, MAKER_PRIVATE_KEY

uv run python grid_maker.py            # простой
# или
uv run python inventory_maker.py       # с inventory management
# или
uv run python taker_bot.py             # taker для тестирования
```

Запускайте в отдельных терминалах с разными MAKER_PRIVATE_KEY (например один Hardhat-аккаунт под maker, другой под taker).

## Параметры стратегии (через env)

| Параметр | По умолчанию | Описание |
|---|---|---|
| `SPREAD_BPS` | 200 | Половина базового спреда от mid в bps. 200 = 2% (т.е. ±1% от mid) |
| `ORDER_SIZE` | 10000000 | Размер каждого уровня в smallest units (10 USDC tokens) |
| `NUM_LEVELS` | 3 | Сколько уровней с каждой стороны |
| `LEVEL_STEP_BPS` | 50 | Шаг между уровнями в bps |
| `REFRESH_INTERVAL_SEC` | 10 | Как часто перерасставлять |
| `ORDER_EXPIRATION_SEC` | 300 | TTL ордера |
| `TARGET_YES_POSITION` | 0 | Целевая позиция YES (inventory_maker) |
| `MAX_INVENTORY` | 50000000 | Макс. позиция (inventory_maker) |

## Логика котирования

Mid-price берётся из orderbook
- Если есть и bid и ask — `(best_bid + best_ask) / 2`
- Если есть только bid — `best_bid`
- Если стакан пуст — `0.5 USDC` (нейтральная цена)

BID-ы размещаются по `mid - half_spread - i * step` (i = 0..num_levels-1)
ASK-и по `mid + half_spread + i * step`

Для inventory_maker mid дополнительно сдвигается на `skew_bps` где
- `skew = -300 bps` если позиция = max_inventory
- `skew = +300 bps` если позиция = -max_inventory
- линейная интерполяция между

## Что делает каждый цикл

1. `cancel_all_my_orders` — отменяет все активные ордера через `DELETE /api/orders/{id}`
2. `get_market` — получает текущее состояние рынка (resolved или нет)
3. `get_orderbook` — для каждого outcome берёт top уровни
4. `get_nonce` — текущий on-chain nonce maker'а
5. Для каждого outcome (YES/NO) вычисляет mid и размещает квоты с обеих сторон
6. Каждый ордер подписывается локально EIP-712 через `eth_account`, отправляется через `POST /api/orders`

## Что НЕ делают эти примеры

- **Hedge** через противоположный outcome (YES + NO = 1 USDC)
- **Slippage защита** через Smart Router preview
- **Расчёт P&L** в реальном времени
- **Адаптивные спреды** на основе волатильности или fill rate
- **Heartbeat** для auto-cancel

Это упрощённые примеры для демонстрации API. Production market maker должен делать всё перечисленное.

## Trust model

Бот хранит приватный ключ локально в env. Все подписи EIP-712 делаются на стороне бота. Бэкенду передаются только подписанные ордера. Если бэкенд скомпрометирован — он может цензурить ваши ордера, но не может украсть средства.
