# Predex

EVM CLOB prediction market. Open source full-stack альтернатива хостируемым предикшен-площадкам. Self-hostable, лицензия MIT.

[English version](./README.md) · [Workflow](./docs/WORKFLOW.md) · [User Cases](./docs/USER_CASES.md)

Predex это бинарный prediction market в стиле Polymarket на Arbitrum + native USDC. В одном репозитории лежит весь стек - контракты Conditional Tokens, off-chain CLOB matching engine, REST и WebSocket API, React UI для торговли. Резолюция сейчас идёт через admin-роль, в roadmap отдельный OracleAdapter с optimistic dispute.

## Стек

| Слой | Технологии |
|---|---|
| Settlement | Arbitrum One / Sepolia, Solidity 0.8.27, OpenZeppelin v5 |
| Collateral | Native USDC (6 decimals) |
| Подпись ордеров | EIP-712 + ECDSA |
| Backend | Python 3.13, Litestar, msgspec, SQLAlchemy async, asyncpg, Redis, web3.py 7, uvloop |
| Хранилище | PostgreSQL плюс Redis ZSET orderbook (или Postgres-only режим) |
| Frontend | React 19, Vite, wagmi/viem, RainbowKit |
| Local infra | Hardhat, Docker Compose |

## Сравнение с Polymarket

| Аспект | Polymarket | Predex |
|---|---|---|
| Сеть | Polygon PoS | Arbitrum One / Sepolia |
| Collateral | USDC.e (bridged) | Native USDC |
| Conditional Tokens | Gnosis CTF, multi-outcome | Свой бинарный YES/NO реестр |
| Order book | Off-chain CLOB, on-chain settlement | Off-chain CLOB, on-chain settlement (та же модель) |
| Подпись ордеров | EIP-712 | EIP-712 |
| Settlement modes | NORMAL, MINT, MERGE | NORMAL, MINT, MERGE |
| Резолюция | UMA optimistic oracle | Admin `reportPayout`, OracleAdapter в roadmap |
| Frontend | Closed source | Open source React + wagmi |
| Backend | Closed source | Open source Python + Litestar |
| Tooling для market makers | py-clob-client (только read-flow открыт) | Open source `grid_maker.py`, `inventory_maker.py`, `taker_bot.py` |
| Self-hosting | Не предусмотрен | First-class, поднимается одной командой |
| Лицензия | Proprietary | MIT |

### Что общего с Polymarket

- Settlement-примитив Conditional Tokens (`splitPosition`, `mergePositions`, `redeemPositions`, `reportPayout`)
- Off-chain CLOB с on-chain matchers и трёхрежимная settlement-модель (`NORMAL`, `MINT` для `BUY+BUY` с `sum=1`, `MERGE` для `SELL+SELL` с `sum=1`)
- EIP-712 подписанные ордера, per-maker nonces и on-chain `cancelOrder`
- Operator-роль которая отправляет матчи но не может двигать средства maker'ов без их подписи

### В чём отличия

- Arbitrum L2 вместо Polygon - дешевле комиссии и финальность через fraud proofs L1
- Бинарный YES/NO реестр вместо общего Gnosis CTF - меньше поверхность, проще аудит
- Native USDC вместо bridged USDC.e - без лишнего хопа на депозитах и выводах
- Admin-резолюция вместо UMA - быстрее, но менее децентрализовано. На `ConditionalTokens` оставлен слот под OracleAdapter с optimistic-механикой
- Полностью open source - контракты, backend, frontend, market maker'ы, интеграционные скрипты. Любое можно форкнуть
- Локальный bootstrap одной командой (hardhat node, контракты, backend, три демо-рынка, три живых grid maker'а) для быстрого онбординга

### Преимущества "из коробки"

- Все стандартные типы ордеров - `LIMIT`, `GTC`, `GTD`, `MARKET`, `FOK`, `IOC`, `POST_ONLY` со строгой pre-trade валидацией
- Smart router с execution preview и slippage cap (`POST /api/smart-orders/preview`)
- WebSocket realtime feed для orderbook, trades, и приватный канал пользователя с heartbeat для market makers
- Два взаимозаменяемых order store (Redis ZSET или Postgres-only) переключается через env, без правок в коде
- On-chain event listener сверяет состояние backend'а с цепочкой после crash и reorg
- EIP-712 подпись на cancellation (без plain DELETE, которому backend должен бы доверять)
- Sliding-window rate limit per (endpoint, IP)
- Bearer-token guarded admin API отдельно от on-chain `ADMIN_ROLE`
- 35 Hardhat тестов на полный жизненный цикл плюс pytest на EIP-712 совместимость, order validator, pricing

## Быстрый старт

Нужно установлено - Node.js 20+, Docker, uv (`curl -LsSf https://astral.sh/uv/install.sh | sh`).

```bash
./scripts/setup-local.sh
```

Скрипт поднимает hardhat node, деплоит контракты, поднимает Postgres и Redis, накатывает миграции, стартует backend, создаёт три демо-рынка, минтит демо-юзеру 10 000 USDC и initial split позицию, запускает по одному `grid_maker.py` на каждый рынок чтобы стаканы были живыми сразу.

В отдельном терминале фронт.

```bash
cd web && npm run dev
# http://localhost:5173
```

Импортировать demo account в MetaMask (адрес и приватный ключ печатаются в конце `setup-local.sh`).

Остановить всё.

```bash
./scripts/teardown.sh
```

End-to-end демо (резолвнуть рынок, забрать выигрыш).

```bash
./scripts/resolve-demo.sh YES
# затем нажать Redeem на /portfolio
```

Полный локальный workflow со сценариями reorg/recovery описан в [`docs/WORKFLOW.md`](./docs/WORKFLOW.md). Все доступные API и контрактные методы каталогизированы в [`docs/USER_CASES.md`](./docs/USER_CASES.md).

## Структура репозитория

```
contracts/        Solidity контракты, Hardhat тесты, deploy скрипты
backend/          Litestar API, matching engine, settlement, workers
web/              React + wagmi UI
scripts/          One-command локальная оркестрация
examples/         Reference market maker боты
docs/             Workflow и user-case справочник
```

## Деплой на Arbitrum

```bash
cd contracts
cp .env.example .env
# заполнить ARBITRUM_RPC_URL, DEPLOYER_PRIVATE_KEY, ARBISCAN_API_KEY
npm run deploy:arbitrum
npm run verify -- --network arbitrum <CTF_ADDRESS> "<USDC>" "<ADMIN>"
npx hardhat export-abi
```

USDC на Arbitrum One это `0xaf88d065e77c8cC2239327C5EDb3A432268e5831` (native).

После деплоя обновить `backend/.env` и `web/.env` с новыми адресами и перезапустить процессы.

## Trust model

- **Maker** подписывает каждый ордер своим кошельком через EIP-712. Приватный ключ не покидает кошелёк
- **Operator** это hot wallet, который отправляет `fillOrder` / `fillOrderMint` / `fillOrderMerge`. Имеет `OPERATOR_ROLE`. Может цензурить матчи но не может двигать средства maker'а без подписи
- **Admin** имеет `ADMIN_ROLE` на `CTFExchange` (pause, fee config) и `DEFAULT_ADMIN_ROLE` плюс `ORACLE_ROLE` на `ConditionalTokens` (создание рынков, reportPayout). Backend Bearer `ADMIN_API_TOKEN` защищает соответствующие REST эндпоинты

Если backend упал - maker может вызвать `CTFExchange.cancelOrder` или `incrementNonce` напрямую и инвалидировать свои ордера. Держатели резолвнутых позиций вызывают `ConditionalTokens.redeemPositions` напрямую.

## Roadmap

- OracleAdapter контракт с optimistic dispute, замена прямого admin `reportPayout`
- Multi-outcome conditions (категорийные рынки)
- Cross-margining связанных conditions
- L2 sequencer fault detection в event listener

## Лицензия

MIT. См. [LICENSE](./LICENSE).

## Автор

Yuri Kachanyuk
- Email - wku@ukr.net
- Telegram - [@trumbler](https://t.me/trumbler)

Баги и feature request через GitHub issues.
