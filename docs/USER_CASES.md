# User Cases

Сценарии использования по слоям. Сгруппировано по ролям и слоям (контракты, backend API, frontend, CLI/скрипты, market maker bots).

Используемые роли
- Trader - подключается кошельком, торгует
- Admin - создаёт рынки и резолвит. Hot wallet с `ADMIN_ROLE`
- Operator - подписывает on-chain settlement транзакции. Hot wallet с `OPERATOR_ROLE`. Внутренняя роль backend
- Market Maker - бот, котирует обе стороны стакана
- Oracle - адрес назначенный per-condition, единственный кто вызывает `reportPayout`. По умолчанию совпадает с Admin

Размерности
- USDC и цены - целочисленные с 6 decimals (1 USDC = 1_000_000)
- Размеры позиций - целочисленные, тот же масштаб 1e6
- `outcome` - `0` для YES, `1` для NO
- `side` - `0` для BUY, `1` для SELL

## Слой контрактов

### `ConditionalTokens`

| Кейс | Роль | Метод | Эффект |
|---|---|---|---|
| Создать рынок | Admin | `prepareCondition(oracle, questionId)` | создаётся `conditionId = keccak256(oracle, questionId)`, эмитится `ConditionPreparation` |
| Получить tokenId позиции | любой | `getPositionId(conditionId, outcomeIndex) view` | `keccak256(conditionId, outcomeIndex)` |
| Сминтить YES+NO из USDC | любой | `splitPosition(conditionId, amount)` | списывает `amount` USDC, выдаёт `amount` YES + `amount` NO |
| Сжечь YES+NO в USDC | любой | `mergePositions(conditionId, amount, recipient)` | сжигает по `amount` обеих позиций, выдаёт `amount` USDC получателю |
| Передать позицию | владелец или approved exchange | `safeTransferFrom(from, to, positionId, amount)` | трансфер токенов внутри реестра |
| Approve exchange | trader | `setApprovalForAll(exchange, true)` | (не используется в текущей версии, exchange зашит как trusted) |
| Резолвнуть рынок | Oracle | `reportPayout(conditionId, [yesPayout, noPayout])` | фиксирует `payouts`, эмитит `ConditionResolution`. Сумма `payouts` должна быть 1 |
| Получить выплату | держатель | `redeemPositions(conditionId, outcomeIndex)` | сжигает позиции, переводит `balance * payouts[outcomeIndex]` USDC |
| Назначить новый exchange (двухступенчато) | Admin | `proposeExchange(addr)` затем после задержки `applyExchange()` | смена trusted exchange |
| Прочитать condition | любой | `getCondition(conditionId) view` | `Condition{oracle, questionId, resolved, payouts, ...}` |

### `CTFExchange`

| Кейс | Роль | Метод | Эффект |
|---|---|---|---|
| Получить domain hash ордера | любой | `hashOrder(order) view` | EIP-712 hash для верификации подписи |
| Проверить ордер до отправки | любой | `isValidOrder(order) view` | `(valid, reason)` без газа |
| Отменить свой ордер on-chain | Maker | `cancelOrder(order)` | `cancelled[hash] = true`, эмитит `OrderCancelled_` |
| Инвалидировать все свои ордера | Maker | `incrementNonce()` | `nonces[maker]++`, все ордера с прошлым nonce невалидны |
| Свести два ордера (NORMAL) | Operator | `fillOrder(maker, taker, fillAmount, sigMaker, sigTaker)` | трансфер позиции и USDC между сторонами |
| Свести два BUY (MINT) | Operator | `fillOrderMint(buyYes, buyNo, fillAmount, sigA, sigB)` | split USDC → выдача YES+NO покупателям |
| Свести два SELL (MERGE) | Operator | `fillOrderMerge(sellYes, sellNo, fillAmount, sigA, sigB)` | merge YES+NO продавцов → выплата USDC |
| Сменить fee receiver | Admin | `setFeeReceiver(addr)` | новый адрес сборщика комиссий |
| Сменить max fee | Admin | `setMaxFeeBps(bps)` (≤ 500) | потолок комиссии |
| Поставить на паузу | Admin | `pause()` | блокирует все fillOrder* |
| Снять паузу | Admin | `unpause()` | разблокирует |
| Выдать роль | Admin | `grantRole(role, addr)` | новый Operator или Admin |

## Слой backend API

Базовый префикс `http://host:8000/api`. Полный OpenAPI на `/schema/swagger`.

### `/api/markets`

| Кейс | Метод | Endpoint | Тело | Auth |
|---|---|---|---|---|
| Список рынков | GET | `/api/markets` | - | - |
| Карточка рынка | GET | `/api/markets/{market_id}` | - | - |
| Создать рынок | POST | `/api/markets` | `CreateMarketRequest{question, question_id}` | Bearer admin |

`question_id` это произвольный `bytes32` hex. Backend сам зовёт `prepareCondition` через operator wallet.

### `/api/admin`

| Кейс | Метод | Endpoint | Тело | Auth |
|---|---|---|---|---|
| Резолвнуть рынок | POST | `/api/admin/resolve` | `ResolveMarketRequest{market_id, outcome}` | Bearer admin |

`outcome` 0 - YES wins, 1 - NO wins. Backend вызывает `reportPayout` с правильным массивом.

### `/api/orders`

| Кейс | Метод | Endpoint | Тело | Auth |
|---|---|---|---|---|
| Разместить ордер | POST | `/api/orders` | `PlaceOrderRequest{market_id, outcome, signed_order}` | EIP-712 подпись внутри `signed_order` |
| Получить ордер по id | GET | `/api/orders/{order_id}` | - | - |
| Список ордеров maker'а | GET | `/api/orders/maker/{address}` | - | - |
| Отменить ордер | DELETE | `/api/orders/{order_id}` | `CancelOrderRequest{order_id, maker, timestamp, signature}` | EIP-712 подпись OrderCancel |

`SignedOrder` содержит `salt, maker, tokenId, makerAmount, takerAmount, side, expiration, nonce, signature`. Хеш и domain см. `web/src/lib/eip712.ts`.

`OrderCancel` подписывает структуру `(orderId, maker, timestamp)`, где `timestamp` - текущий unix-second. Подпись действительна `MAX_CANCEL_AGE_SEC` (5 минут по умолчанию).

### `/api/smart-orders`

Smart router принимает выскоуровневую спецификацию и сам считает `tokenId`, `makerAmount`, `takerAmount`.

| Кейс | Метод | Endpoint | Тело | Возвращает |
|---|---|---|---|---|
| Превью execution plan | POST | `/api/smart-orders/preview` | `SmartOrderRequest` без `signed_order` | `ExecutionPlan` |
| Разместить smart-order | POST | `/api/smart-orders` | `SmartOrderRequest` (включая `signed_order`) | `OrderRecord` |

`SmartOrderRequest` поля
- `market_id, outcome, side, order_type, size, price?, max_slippage_bps?, signed_order`

`order_type` - один из `LIMIT/GTC/GTD/MARKET/FOK/IOC/POST_ONLY`. Поведение каждого описано в `app/services/order_validator.py`.

### `/api/orderbook`

| Кейс | Метод | Endpoint | Возвращает |
|---|---|---|---|
| Снапшот стакана | GET | `/api/orderbook/{market_id}/{outcome}` | `OrderbookSnapshot{bids, asks, last_updated}` |

`bids` и `asks` - агрегированные `OrderbookLevel{price, size, order_count}`, отсортированные по price.

### `/api/portfolio`

| Кейс | Метод | Endpoint | Возвращает |
|---|---|---|---|
| Полный портфель | GET | `/api/portfolio/{address}` | `PortfolioResponse{positions, usdc_balance, open_orders_count}` |

Позиции включают `yes_balance, no_balance, yes_price, no_price` и флаг `resolved` с `outcome`.

### WebSocket

| Канал | Path | Кто шлёт что |
|---|---|---|
| Публичный orderbook | `ws://host/ws/market/{market_id}/{outcome}` | сервер шлёт `order.new/update/cancel/expired`, `trade.new`. Клиент шлёт `ping` для keepalive |
| Приватный feed пользователя | `ws://host/ws/user/{address}` | сервер шлёт события его ордеров и филлов. Клиент-MM обязан слать `heartbeat` каждые `HEARTBEAT_TIMEOUT_SEC/2` |

Формат сообщений `{"type": "<event>", "data": {...}}`.

### Прочее

| Кейс | Метод | Endpoint | Назначение |
|---|---|---|---|
| Health-check | GET | `/health` | используется setup-local.sh, мониторингом |
| OpenAPI schema | GET | `/schema/swagger` | UI |
| Rate-limit | - | - | sliding window per (endpoint, IP), управляется `RATE_LIMIT_ENABLED` |

## Слой frontend (React)

Маршруты определены в `web/src/App.tsx`.

| Страница | URL | Возможности |
|---|---|---|
| Markets list | `/` | список рынков, live-обновление цен через polling |
| Market detail | `/m/{market_id}` | стакан YES/NO, форма размещения ордера, мои открытые ордера, cancel |
| Portfolio | `/portfolio` | позиции, USDC баланс, redeem кнопки для resolved рынков |
| Admin | `/admin` | создание рынка, резолюция (требует `VITE_ADMIN_TOKEN`) |

Trader-кейсы

- Подключить кошелёк через RainbowKit (MetaMask, WalletConnect, Coinbase, Rainbow)
- Approve USDC на Exchange и CTF одной транзакцией каждое (если ещё не сделано)
- Подписать ордер EIP-712 через `useSignTypedData` и отправить на backend
- Подписать cancel `OrderCancel` через EIP-712 и отправить `DELETE /api/orders/{id}`
- Cancel напрямую через контракт (`CTFExchange.cancelOrder` / `incrementNonce`) если backend недоступен
- Redeem позиций после резолюции через `CTF.redeemPositions(conditionId, outcomeIndex)` напрямую writeContract

Admin-кейсы из UI

- Создать рынок (`question`, `question_id`) - вызывается `POST /api/markets`
- Резолвнуть рынок (`market_id`, `outcome`) - вызывается `POST /api/admin/resolve`

## Слой CLI и скрипты

### `scripts/`

| Скрипт | Что делает |
|---|---|
| `setup-local.sh` | поднимает весь стек одной командой (см. `docs/WORKFLOW.md`) |
| `teardown.sh` | останавливает hardhat, backend, docker compose, market makers |
| `resolve-demo.sh YES\|NO [mkt_id]` | резолвит первый или указанный демо-рынок |
| `seed-demo.mjs` | создаёт три демо-рынка через API |
| `integration-test.sh` | end-to-end интеграционный прогон без UI |

### `contracts/scripts/`

| Скрипт | Запуск | Назначение |
|---|---|---|
| `deploy.ts` | `npm run deploy:local` / `:arbitrumSepolia` / `:arbitrum` | деплой трёх контрактов с настройкой ролей |
| `export-abi.ts` | `npm run export-abi` | копия ABI в `backend/app/services/abi/` |
| `create-market.ts` | `QUESTION=... QUESTION_ID=0x... npx hardhat run scripts/create-market.ts --network <net>` | создание рынка напрямую через контракт |
| `report-payout.ts` | `CONDITION_ID=0x... OUTCOME=0 npx hardhat run scripts/report-payout.ts --network <net>` | резолюция напрямую через контракт |
| `fund-users.ts` | через `setup-local.sh` | mint USDC + approve + initial split позиций |
| `print-order-hash.ts` | `npx hardhat run scripts/print-order-hash.ts` | печатает EIP-712 hash для конкретного ордера, нужен для отладки совместимости |

### `backend`

| Команда | Назначение |
|---|---|
| `uv run alembic upgrade head` | накатить миграции |
| `uv run alembic revision -m "..." --autogenerate` | сгенерировать новую ревизию |
| `uv run pytest` | прогон pytest |
| `uv run litestar --app app.main:app run` | запуск сервера |

## Market maker bots (`examples/market-maker/`)

Готовые шаблоны. Каждый подписывает ордера локально и шлёт через REST.

| Бот | Что делает |
|---|---|
| `grid_maker.py` | grid market maker с фиксированным spread (`SPREAD_BPS`), `NUM_LEVELS` уровней по `LEVEL_STEP_BPS` шагу, рефреш `REFRESH_INTERVAL_SEC` |
| `inventory_maker.py` | то же плюс skew от текущей позиции, `MAX_INVENTORY` лимит |
| `taker_bot.py` | случайные taker-ордера для генерации трейдов в демо |
| `user_trade.py` | хелпер для ad-hoc торговли с консоли |
| `clob_client.py` | общий REST клиент с EIP-712 подписью |

Параметры через env. Список см. в `examples/market-maker/README.md`.

## Smoke-чеклист после изменений

| Что | Команда |
|---|---|
| Контракты компилятся | `cd contracts && npm run compile` |
| Контрактные тесты зелёные | `cd contracts && npm run test` |
| Backend lint и type-check | `cd backend && uv run ruff check app/ && uv run mypy app/` |
| Backend тесты | `cd backend && uv run pytest` |
| Web билдится | `cd web && npm run build` |
| Локальный стек поднимается | `./scripts/teardown.sh && ./scripts/setup-local.sh` |
| End-to-end интеграционный прогон | `./scripts/integration-test.sh` |
