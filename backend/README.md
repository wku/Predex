# CTF CLOB Backend

Python бэкенд для CTF prediction market. Stack
- Python 3.13 + Litestar + msgspec
- SQLAlchemy 2.0 async + asyncpg + Alembic
- Redis (горячий orderbook) с hiredis
- web3.py 7 async для Arbitrum
- structlog, uvloop


## Архитектура

```
HTTP запросы ─→ Litestar
                │
                ├─ POST /api/orders             ─→ validate (EIP-712 sig, nonce, balance, allowance) ─→ Redis + Postgres
                ├─ POST /api/smart-orders/      ─→ Smart Router (multi-level execution, slippage check) → place
                ├─ POST /api/smart-orders/preview
                ├─ GET  /api/orderbook/{m}/{o}  ─→ Redis ZSET aggregate
                ├─ GET  /api/markets            ─→ Postgres
                ├─ POST /api/markets [admin]    ─→ Web3.prepareCondition + Postgres
                ├─ POST /api/admin/resolve [admin] ─→ Web3.reportPayout
                └─ GET  /api/portfolio/{addr}   ─→ Web3.balanceOf positions + USDC

Фоновые задачи (asyncio.Task в lifespan):
   Matching Engine — каждые 100ms, NORMAL/MINT/MERGE
   Settlement Worker — очередь, отправка transactions
   Block Monitor — каждые 15s, expire ордеров
```

## Структура

```
app/
├── main.py                    Litestar app + lifespan
├── core/config.py             msgspec Settings из env
├── api/
│   ├── markets.py             markets + admin (resolve)
│   ├── orders.py              orders + smart-orders + preview
│   ├── orderbook.py           aggregated bids/asks
│   └── portfolio.py           positions + balance по адресу
├── services/
│   ├── matching_engine.py     price-time priority + три режима
│   ├── order_manager.py       Redis + Postgres CRUD
│   ├── settlement.py          очередь → Web3 fillOrder/Mint/Merge
│   ├── smart_router.py        multi-level execution planner
│   ├── block_monitor.py       expire ордеров по timestamp
│   ├── web3_client.py         async обёртка над контрактами
│   └── abi/                   ABI файлы (из contracts/, через export-abi)
├── db/
│   ├── database.py            async engine + session factory
│   ├── models.py              SQLAlchemy ORM
│   └── redis_client.py        async Redis pool
├── models/schemas.py          msgspec DTO
└── utils/
    ├── eip712.py              хеширование Order
    ├── pricing.py             derive yes/no prices
    └── admin_auth.py          Bearer token guard
migrations/                    Alembic
tests/
```

## Установка

```bash
# uv (рекомендуется)
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync

# или через pip
pip install -e .
```

## Запуск локально

```bash
# 1. Инфраструктура (postgres + redis)
docker compose up -d

# 2. Конфиг
cp .env.example .env
# Заполнить DEPLOYER_PRIVATE_KEY, адреса контрактов после деплоя

# 3. Миграции
uv run alembic upgrade head

# 4. Сервер (требует контракты задеплоены и ABI экспортированы)
uv run litestar --app app.main:app run --host 0.0.0.0 --port 8000

# Альтернатива:
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

OpenAPI/Swagger UI на http://localhost:8000/schema/swagger.

## Тесты

```bash
uv run pytest                    # все тесты
uv run pytest tests/test_eip712.py -v
```

## Создание первого рынка через API

```bash
curl -X POST http://localhost:8000/api/markets \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer change-me-in-production" \
  -d '{
    "question": "Will BTC reach 200k by 2026?",
    "question_id": "0x0000000000000000000000000000000000000000000000000000000000000001"
  }'
```

## Размещение ордера (фронт)

Подпись делается на стороне клиента EIP-712, потом отправляется на бэкенд.

```javascript
// Frontend (wagmi/viem пример)
import { useSignTypedData } from 'wagmi'

const domain = {
  name: 'CTFExchange',
  version: '1',
  chainId: 42161,
  verifyingContract: EXCHANGE_ADDRESS,
}

const types = {
  Order: [
    { name: 'salt', type: 'uint256' },
    { name: 'maker', type: 'address' },
    { name: 'tokenId', type: 'uint256' },
    { name: 'makerAmount', type: 'uint256' },
    { name: 'takerAmount', type: 'uint256' },
    { name: 'side', type: 'uint8' },
    { name: 'expiration', type: 'uint256' },
    { name: 'nonce', type: 'uint256' },
  ],
}

const signature = await signTypedDataAsync({ domain, types, message: order })

// Отправить
fetch('/api/orders', {
  method: 'POST',
  body: JSON.stringify({
    market_id: 'mkt_...',
    outcome: 0,
    signed_order: { ...order, signature }
  })
})
```

## Резолюция рынка (admin)

```bash
curl -X POST http://localhost:8000/api/admin/resolve \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer change-me-in-production" \
  -d '{"market_id": "mkt_...", "outcome": 0}'
```

## Advanced order types

`POST /api/smart-orders/` поддерживает следующие типы (поле `order_type`)

| Тип | Поведение |
|---|---|
| `GTC` или `LIMIT` | Good-Til-Cancelled. Дефолт, висит до явной отмены или expiration |
| `GTD` | Good-Til-Date. Аналог GTC с явно заданным expiration |
| `MARKET` | Кроссит стакан до полного fill. Reject если ликвидности недостаточно |
| `FOK` | Fill-Or-Kill. Должен исполниться полностью при размещении, иначе reject без записи |
| `IOC` | Immediate-Or-Cancel. Исполняет сколько может сразу, остаток отменяется matching engine'ом сразу после первого цикла |
| `POST_ONLY` | Должен быть maker. Reject если price кроссит лучшую противоположную котировку |

Все типы кроме GTC/GTD/LIMIT валидируются через `OrderValidator` (`app/services/order_validator.py`) до записи в БД.

Пример FOK через curl

```bash
curl -X POST http://localhost:8000/api/smart-orders \
  -H "Content-Type: application/json" \
  -d '{
    "market_id": "mkt_...",
    "outcome": 0,
    "side": 0,
    "order_type": "FOK",
    "size": 50000000,
    "signed_order": { ... }
  }'
```

Если в стакане недостаточно противоположной ликвидности — придёт 400 с описанием причины. Если достаточно — ордер размещается и matching engine исполнит его в ближайшем цикле.

## Market maker bot examples

Готовые примеры в `../examples/market-maker/`
- `grid_maker.py` — простой grid market maker с фиксированным спредом
- `inventory_maker.py` — с inventory management и skew от позиции
- `taker_bot.py` — случайный taker для генерации трейдов

Каждый bot подписывает ордера локально EIP-712 и общается с бэкендом через REST. Приватный ключ не передаётся.

## WebSocket realtime feed

Два публичных эндпойнта

| Path | Описание |
|---|---|
| `/ws/market/{market_id}/{outcome}` | Публичный фид orderbook updates и trades по одному outcome |
| `/ws/user/{address}` | Приватный фид событий пользователя (свои ордера, свои филлы) + heartbeat для market makers |

Формат сообщений
```json
{"type": "order.new" | "order.update" | "order.cancel" | "order.expired" | "trade.new", "data": {...}}
```

Клиент шлёт `"ping"` для keepalive (сервер отвечает `"pong"`). Market makers через `/ws/user` обязаны слать `"heartbeat"` каждые `HEARTBEAT_TIMEOUT_SEC/2` секунд — сервер отвечает `"hb-ack"`. Если heartbeat прекращается на `HEARTBEAT_TIMEOUT_SEC`, все активные ордера maker'а отменяются.

Пример JS клиента
```javascript
const ws = new WebSocket("ws://localhost:8000/ws/user/0xABC...")
ws.onmessage = (e) => {
  const evt = JSON.parse(e.data)
  if (evt.type === "trade.new") console.log("Filled!", evt.data)
}
// Heartbeat для market makers
setInterval(() => ws.send("heartbeat"), 15000)
```

## EIP-712 cancellation

`DELETE /api/orders/{order_id}` теперь требует подписанный EIP-712 cancel request

```javascript
const domain = {
  name: "CTFExchange",
  version: "1",
  chainId: 42161,
  verifyingContract: EXCHANGE_ADDRESS,
}
const types = {
  OrderCancel: [
    { name: "orderId", type: "string" },
    { name: "maker", type: "address" },
    { name: "timestamp", type: "uint256" },
  ],
}
const timestamp = Math.floor(Date.now() / 1000)
const signature = await signTypedDataAsync({
  domain, types,
  message: { orderId: "ord_xxx", maker: makerAddress, timestamp }
})
await fetch(`/api/orders/ord_xxx`, {
  method: "DELETE",
  body: JSON.stringify({ order_id: "ord_xxx", maker: makerAddress, timestamp, signature })
})
```

Подписи действительны 5 минут (`MAX_CANCEL_AGE_SEC`). Защищает от подделки и replay.

## Rate limiting

Sliding window через Redis. Лимиты per endpoint+client_ip

| Endpoint | Лимит |
|---|---|
| POST /api/orders, /api/smart-orders | 30 req/min |
| DELETE /api/orders | 60 req/min |
| POST /api/admin/*, /api/markets | 10 req/min |
| GET /api/* | 120 req/min |

При превышении — 429 с `Retry-After` header. WebSocket, /health, /schema не лимитируются.

## On-chain event listener

Фоновый сервис опрашивает блоки Arbitrum каждые `EVENT_POLL_INTERVAL_SEC` (30 sec default), читает события `OrderFilled` и `OrderCancelled_` из CTFExchange и синхронизирует БД с реальностью on-chain.

Применение
- Восстановление после crash между matching и settlement
- Детектирование reorg — если событие "пропало" и появилось снова в новом блоке
- Синхронизация при cancel ордера через прямой контракт-call (а не через API)

Last processed block хранится в Redis (`events:last_block`). Если хочется переиграть события с конкретного блока — установите `EVENT_START_BLOCK` в env и удалите ключ из Redis.

## Heartbeat для market makers

Описан выше в секции WebSocket. Worker `HeartbeatWorker` каждые `HEARTBEAT_CHECK_INTERVAL_SEC` (10 sec default) проверяет всех зарегистрированных maker'ов и отменяет ордера тех у кого heartbeat истёк.

Регистрация автоматическая при подключении к `/ws/user/{address}`. Отписка — при разрыве WS соединения.

## PostgreSQL persistence (альтернатива Redis)

По умолчанию orderbook хранится в Redis (быстрее, sub-1ms reads). Для production где Redis это лишняя зависимость или нужна транзакционность, можно переключить на чистый Postgres

```bash
ORDER_STORE_BACKEND=postgres
```

Postgres-only вариант
- Все CRUD ордеров через `PostgresOrderStore` (`app/services/postgres_store.py`)
- Стакан вычисляется через `SELECT ... ORDER BY price LIMIT` с индексом `ix_orders_book`
- Производительность: <10ms на стакан до 1000 ордеров, ~50ms на 10k
- Pub/sub события всё равно через Redis (это event bus, не store)
- Кеш market и heartbeat counters остаются в Redis

Не требует данных Redis для recovery, restore_from_db становится no-op.

## Trust model

- Admin (через `ADMIN_API_TOKEN` Bearer) — создаёт рынки, резолвит. Это hot wallet `ADMIN_PRIVATE_KEY` который имеет роль ADMIN_ROLE в Exchange и owner в CTF
- Operator (`OPERATOR_PRIVATE_KEY`) — подписывает `matchOrders` транзакции. Имеет роль OPERATOR_ROLE
- Maker — каждый клиент. Подписывает свои ордера EIP-712 без передачи приватного ключа на бэкенд

## Production-readiness checklist

| Компонент | Статус |
|---|---|
| EIP-712 верификация ордеров | done |
| Order types: GTC, GTD, MARKET, FOK, IOC, POST_ONLY | done |
| WebSocket realtime feed (orderbook + user) | done |
| Heartbeat для market makers | done |
| Retry/reorg handling в settlement | done |
| Rate limiting на API | done |
| EIP-712 cancellation подписи | done |
| On-chain event listener | done |
| PostgreSQL persistence как альтернатива Redis | done |
| Восстановление orderbook при рестарте (Redis backend) | done |
| Alembic миграции | done |
| Auto-expire ордеров по timestamp | done |
| Auto admin auth (Bearer token) | done |

