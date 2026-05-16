# Workflow

Описание сквозного потока проекта от поднятия локального стека до резолюции рынка и redeem. Документ держится синхронным с `scripts/setup-local.sh`, `backend/app/main.py`, `contracts/scripts/deploy.ts`.

## Содержание

- Локальный bootstrap
- Поток ордера end-to-end
- Settlement и идемпотентность
- Резолюция и redeem
- Background workers
- Деплой на Arbitrum
- Reorg и recovery

## Локальный bootstrap

Один скрипт `./scripts/setup-local.sh` поднимает весь стек. Шаги в порядке исполнения.

1. Проверка предусловий (node, npm, docker, uv)
2. Запуск hardhat node на `127.0.0.1:8545`, chainId `31337`. PID в `.local-state/hardhat.pid`
3. `npx hardhat run scripts/deploy.ts --network localhost`. Деплоятся `MockUSDC`, `ConditionalTokens(admin, USDC)`, `CTFExchange(ctf, USDC, admin, operator, feeReceiver)`. Адреса в `contracts/deployments/localhost.json`
4. `npx hardhat export-abi` копирует ABI в `backend/app/services/abi/`
5. Генерация `backend/.env` и `web/.env` с адресами и ключами hardhat-mnemonic
6. `docker compose up -d` (Postgres 5432 + Redis 6379) из `backend/docker-compose.yml`
7. `uv run alembic upgrade head` накатывает миграции
8. `uv run uvicorn app.main:app` запускает backend на `:8000`. Health-check `GET /health` ждётся до 60с
9. `node scripts/seed-demo.mjs` создаёт три демо-рынка через `POST /api/markets` с `Authorization: Bearer local-admin-token`. Список сохраняется в `.local-state/demo-markets.json`
10. `npx hardhat run scripts/fund-users.ts` минтит 10000 USDC демо-юзеру и maker'у, делает approve на CTF и Exchange, инициализирует split позиции
11. На каждый созданный рынок поднимается отдельный процесс `examples/market-maker/grid_maker.py` через `uv run`. PID-ы в `.local-state/maker.pids`

После завершения web стартуется отдельно через `cd web && npm run dev`.

## Поток ордера end-to-end

Последовательность от подписи в браузере до on-chain transfer.

```
[Browser]                    [Backend]                      [Chain]
   |                            |                              |
   |--EIP-712 sign Order------->|                              |
   |  POST /api/orders          |                              |
   |                            |--validator (sig, nonce,      |
   |                            |  balance, allowance,         |
   |                            |  order type)                 |
   |                            |--store.write (Redis ZSET     |
   |                            |  или Postgres) + DB row      |
   |<--{order_id, status}-------|                              |
   |                            |                              |
   |                            |--MatchingEngine tick--->     |
   |                            |  (каждые ~100ms)             |
   |                            |  находит match на YES BUY    |
   |                            |  vs YES SELL → NORMAL        |
   |                            |  или BUY YES + BUY NO,       |
   |                            |  prices sum = 1.0 → MINT     |
   |                            |  или SELL YES + SELL NO,     |
   |                            |  prices sum = 1.0 → MERGE    |
   |                            |                              |
   |                            |--SettlementWorker queue      |
   |                            |--web3 fillOrder/Mint/Merge-->|
   |                            |                              |--CTF.transfer
   |                            |                              |--Emit OrderFilled
   |                            |<--tx mined, event-----------|
   |                            |--update DB: filled_size,     |
   |                            |  status (FILLED/PARTIAL)     |
   |                            |--EventPublisher pub/sub      |
   |<--ws order.update----------|                              |
   |<--ws trade.new-------------|                              |
```

Ключевые места.

- Подпись `Order(salt, maker, tokenId, makerAmount, takerAmount, side, expiration, nonce)` через `wagmi.useSignTypedData`. Domain `{name: "CTFExchange", version: "1", chainId, verifyingContract: EXCHANGE_ADDRESS}`. Файл `web/src/lib/eip712.ts`
- Backend валидация в `app/services/order_validator.py`. Если правило order type не выполнено (POST_ONLY кроссит, FOK не может быть полностью исполнен и т.п.), ордер отклоняется до записи
- Запись в store через `app/services/order_manager.py`. Backend выбирается через `app/services/store_factory.py` в зависимости от `ORDER_STORE_BACKEND`
- Matching в `app/services/matching_engine.py`, цикл `MATCHING_INTERVAL_MS` (200ms по умолчанию для локалки, 100ms для прод)
- Settlement в `app/services/settlement.py`. Перед отправкой `fillOrder` читается on-chain `filledAmount`. Если он уже покрывает плановый fill, транзакция не отправляется
- Pub/sub события в Redis канал `pub:orderbook:{market}:{outcome}`, `pub:trades:{market}`, `pub:user:{address}`. WebSocket handlers в `app/api/websockets.py`

## Settlement и идемпотентность

Три entry point на `CTFExchange`.

| Entry point | Когда выбирается | Что делает on-chain |
|---|---|---|
| `fillOrder(makerOrder, takerOrder, fillAmount, sigMaker, sigTaker)` | оба ордера пересекаются по одному `tokenId`, противоположные `side` | `safeTransferFrom` позиции и USDC между сторонами |
| `fillOrderMint(buyYes, buyNo, fillAmount, sigA, sigB)` | оба BUY на разных outcome, цены целочисленно дают 1.0 USDC | `splitPosition` создаёт YES+NO из collateral, затем выдача каждому покупателю |
| `fillOrderMerge(sellYes, sellNo, fillAmount, sigA, sigB)` | оба SELL на разных outcome, цены целочисленно дают 1.0 USDC | `mergePositions` сжигает YES+NO у продавцов и возвращает USDC |

Идемпотентность settlement worker'а строится на `mapping(bytes32 => uint256) public filledAmount` в `CTFExchange`. Перед каждой попыткой backend читает `filledAmount[orderHash]` и пересчитывает оставшуюся часть. Двойная отправка приводит либо к no-op (`fillAmount == 0`), либо к revert по `OrderFullyFilled`.

Anti-replay
- На уровне ордера `filledAmount` плюс `cancelled[orderHash]`
- На уровне maker'а `nonces[maker]`. `incrementNonce()` инвалидирует все ордера этого maker'а с предыдущим nonce

## Резолюция и redeem

Создание рынка
1. Admin шлёт `POST /api/markets` с `Authorization: Bearer ADMIN_API_TOKEN` и телом `{question, question_id}`
2. Backend через `web3_client` вызывает `ConditionalTokens.prepareCondition(oracleAddress, questionId)`. `oracleAddress` это admin hot wallet
3. Возвращается `conditionId = keccak256(oracle, questionId)`. Создаются `tokenId` для YES (outcome 0) и NO (outcome 1) через `getPositionId`
4. В Postgres пишется `markets` row со связью `condition_id → token_id_yes, token_id_no`

Резолюция
1. Admin шлёт `POST /api/admin/resolve` с `{market_id, outcome}` (`0` = YES, `1` = NO)
2. Backend вызывает `ConditionalTokens.reportPayout(conditionId, [1, 0])` или `[0, 1]`
3. Контракт фиксирует `payouts[conditionId]` и эмитит `ConditionResolution`
4. EventListener видит событие, обновляет `markets.status = "resolved"` и публикует `market.resolved` в WS

Redeem
1. Holder выигрышной позиции вызывает `ConditionalTokens.redeemPositions(conditionId, winningOutcomeIndex)` напрямую через wagmi `writeContract` с фронта
2. Контракт сжигает токены и переводит USDC `payout = balance * payouts[winningOutcomeIndex]`
3. Web слушает success транзакции и пересчитывает `Portfolio` через `GET /api/portfolio/{address}`

Цены ордеров не пересчитываются при резолюции. Они просто становятся неактуальными, ордера auto-expire через `BlockMonitor` или явный cancel.

## Background workers

Стартуют в Litestar `lifespan` (`app/main.py`).

| Worker | Файл | Период | Назначение |
|---|---|---|---|
| MatchingEngine | `services/matching_engine.py` | `MATCHING_INTERVAL_MS` | сведение ордеров, постановка matches в settlement queue |
| SettlementWorker | `services/settlement.py` | event-driven по queue | подписание и отправка fillOrder/Mint/Merge |
| BlockMonitor | `services/block_monitor.py` | `BLOCK_POLL_INTERVAL_SEC` | auto-expire ордеров чей `expiration < now` |
| EventListener | `services/event_listener.py` | `EVENT_POLL_INTERVAL_SEC` | sync `OrderFilled`, `OrderCancelled_`, `ConditionResolution` с Postgres |
| HeartbeatWorker | `services/heartbeat_manager.py` | `HEARTBEAT_CHECK_INTERVAL_SEC` | отмена ордеров market maker'ов с истёкшим heartbeat |

Каждый worker управляется флагом в `core/config.py` (например `SETTLEMENT_ENABLED`, `EVENT_LISTENER_ENABLED`).

## Деплой на Arbitrum

Sepolia testnet.

```bash
cd contracts
cp .env.example .env  # ARBITRUM_SEPOLIA_RPC_URL, DEPLOYER_PRIVATE_KEY, ARBISCAN_API_KEY
npm run deploy:arbitrumSepolia
npm run verify -- --network arbitrumSepolia <CTF_ADDR> "<USDC>" "<ADMIN>"
npx hardhat export-abi
```

Mainnet (Arbitrum One).

```bash
cd contracts
npm run deploy:arbitrum
npm run verify -- --network arbitrum <CTF_ADDR> "<USDC>" "<ADMIN>"
```

Адреса попадают в `contracts/deployments/<network>.json`. Backend и web переключаются установкой соответствующих `.env` (см. `backend/.env.example`, `web/.env.example`).

USDC на Arbitrum One это `0xaf88d065e77c8cC2239327C5EDb3A432268e5831` (native USDC). На Sepolia используется тестовый USDC из bridge.

## Reorg и recovery

Сценарий 1 - backend упал между matching и settlement
- Match попал в queue, но `fillOrder` не отправлен. После restart `EventListener` опрашивает блоки от `events:last_block` в Redis и не находит `OrderFilled`. Settlement пересчитывается из `filledAmount` on-chain и недоснятые матчи переотправляются

Сценарий 2 - reorg на Arbitrum
- `EventListener` хранит обработанные `(block_number, tx_hash, log_index)`. При следующем poll проверяет, что `tx_hash` всё ещё в канонической цепочке. Если событие "пропало", соответствующий `Trade` row помечается `reorg_pending`, ждётся появления в новом блоке. Если не появилось за `REORG_GRACE_BLOCKS`, fill откатывается в DB и пересчитывается `remaining_size`

Сценарий 3 - cancel напрямую через контракт
- Maker позвал `CTFExchange.cancelOrder(order)` или `incrementNonce()` минуя backend
- `EventListener` ловит `OrderCancelled_` (или просто видит что `nonces[maker]` сдвинулся), помечает соответствующие orders статусом `CANCELLED` и публикует `order.cancel` в WS

Сценарий 4 - переиграть события с конкретного блока
```bash
redis-cli DEL events:last_block
# затем выставить в backend/.env
EVENT_START_BLOCK=12345678
# и перезапустить backend
```

## Тесты

| Слой | Что прогнать | Команда |
|---|---|---|
| Контракты | unit + e2e | `cd contracts && npm run test` |
| Контракты | gas snapshot | `cd contracts && npm run test:gas` |
| Контракты | coverage | `cd contracts && npm run coverage` |
| Backend | pytest | `cd backend && uv run pytest` |
| Backend | EIP-712 совместимость | `cd backend && uv run pytest tests/test_eip712.py -v` |
| Backend | order types | `cd backend && uv run pytest tests/test_order_validator.py -v` |
| Web | build | `cd web && npm run build` |

Скрипт `scripts/integration-test.sh` поднимает локальный стек, прогоняет полный сценарий create market → place orders → match → settle → resolve → redeem.

## Полная очистка

```bash
./scripts/teardown.sh
docker compose -f backend/docker-compose.yml down -v
cd contracts && rm -rf cache typechain-types artifacts
rm -rf .local-state
```
