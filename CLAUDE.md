# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

При расхождениях между этим файлом и `PROJECT_GUIDELINES.md` приоритет за `CLAUDE.md`, так как он отражает специфику проекта. Универсальные правила лежат в `PROJECT_GUIDELINES.md` и продублированы ниже в разделах "Working agreements" и "Architectural constraints".

## Working agreements

Правила взаимодействия. Действуют для каждой задачи в этом репозитории.

### Методология

- Критичные вопросы, без которых задача не выполнима, задавать до начала работы
- Делать только то, что сказано. Не добавлять рефакторинги, переименования и уборку соседнего кода без запроса
- При диагностике проблемы пошагово изучить код, определить причину со стопроцентной точностью и обосновать диагноз. Формулировки вида "скорее всего" неприемлемы, нужно либо доказать причину, либо предложить способ её установить однозначно
- Запрет на временные решения и обходные пути. Чинить первопричину, а не симптом
- При недостаточности данных запрашивать недостающие файлы вместо догадок
- Возвращать полные пути к файлам при правках
- Скептический подход с критической оценкой входных данных
- Логи для диагностики добавлять, существующие не убирать без явной команды
- Сначала описывать бизнес-логику и алгоритм, код писать после явного подтверждения
- Приоритет фиксов над улучшениями функционала

### Стиль пользовательских ответов и текстовой документации

- Ответы на русском, если не запрошено иное
- Без верхнего регистра для эмфазы в прозе
- Без буквы "ё", заменять на "е"
- Без длинного тире, заменять на дефис
- Без обобщающих эпитетов (все, всех, полный, исчерпывающий и подобные)
- Без иконок и эмодзи
- Без двоеточий в конце предложений и перед списками
- Минималистичное форматирование, формальный тон без лестных характеристик

### Код

- Минимум кода при сохранении функциональности, переиспользование существующих модулей в приоритете
- Без комментариев в коде, если явно не запрошены
- Существующую функциональность не сокращать
- Минимум новых файлов, создавать только необходимые
- Обязательное логирование для диагностики через `structlog` (backend), `console.log` или Vite dev tools (web), `console.log`/`hardhat` в скриптах деплоя

## Architectural constraints

- Архитектура проекта (`contracts/` + `backend/` + `web/` + `scripts/`) не меняется без явного запроса. Не предлагать архитектурные модификации
- Сигнатуры публичных функций, REST/WS API и msgspec-схем (`backend/app/models/schemas.py`) не меняются без согласования
- Контракт между `backend` и `contracts/` фиксирован через EIP-712 domain `{name: "CTFExchange", version: "1"}` и JSON ABI в `backend/app/services/abi/`. Любое изменение signature тянет за собой одновременное обновление обеих сторон
- Существующие тесты не модифицируются ради зелёного прогона. Тест, ловящий регрессию, фиксится в коде, не в тесте
- Запрещены `# type: ignore`, `// @ts-ignore`, `eslint-disable`, `noqa` и `--no-verify` без явного запроса
- Решать проблему без удаления валидации, без bypass auth и без отключения rate limiting

## Post-release policy

Применяется к стабилизированным компонентам - контрактам после деплоя на любую публичную сеть (Arbitrum Sepolia, Arbitrum One) и к backend после прод-нагрузки.

- Только точечные фиксы, минимальные диффы, изменения строго в границах задачи
- Без переименований, без перестановки функций, без уборки соседнего кода
- Документация и тесты обязательны для каждой новой строки и ветки нового кода
- Если фикс затрагивает gas snapshot или performance benchmark, регенерировать артефакт и приложить к фиксу
- Существующую тестовую инфраструктуру (фикстуры, базовые классы, моки в `backend/tests/`, helpers в `contracts/test/`) не трогать

## Project Overview

Polymarket-style CTF (Conditional Token Framework) prediction market на Arbitrum + USDC. Три независимых компонента стоят рядом.

- `contracts/` - Hardhat + Solidity (ConditionalTokens, CTFExchange, MockUSDC)
- `backend/` - Python 3.13, Litestar, SQLAlchemy async, Redis, web3.py
- `web/` - React 19 + Vite + wagmi/viem + RainbowKit
- `scripts/` - one-command локальная оркестрация стека
- `examples/market-maker/` - референсные боты (grid_maker, inventory_maker, taker_bot)

Контракты деплоятся первыми, ABI экспортируются в backend, адреса пишутся в `backend/.env` и `web/.env`.

Core concepts

- Conditional Tokens (YES/NO позиции по бинарным исходам, USDC collateral)
- CLOB поверх EIP-712 подписанных ордеров с тремя режимами settlement (NORMAL, MINT, MERGE)
- Централизованная резолюция через admin `reportPayout`. В roadmap отдельный OracleAdapter с optimistic dispute
- Off-chain matching + on-chain settlement

## Hot paths

Регрессия по latency или throughput на этих путях критична. Любое изменение оценивать против gas snapshot или нагрузочного прогона.

- `MatchingEngine.run` в `backend/app/services/matching_engine.py` - цикл ~100ms, обрабатывает активный orderbook
- `POST /api/orders` и `POST /api/smart-orders` - синхронный путь валидации EIP-712 и записи в store
- `GET /api/orderbook/{market}/{outcome}` - Redis ZSET aggregate или Postgres `ix_orders_book`
- `CTFExchange.fillOrder` / `fillOrderMint` / `fillOrderMerge` - газ за каждое сведение, gas snapshot через `npm run test:gas`
- `EventListener._poll_block_range` в `backend/app/services/event_listener.py` - линейно растёт с задержкой и размером блока

## Build & Verification Commands

### One-command local stack

```bash
./scripts/setup-local.sh     # hardhat node + deploy + ABI export + docker postgres/redis + миграции + backend + 3 демо-рынка + 3 grid_maker процесса
./scripts/teardown.sh        # остановить всё
./scripts/resolve-demo.sh YES|NO [mkt_id]
```

State (PID, логи, deploy output, `demo-markets.json`) лежит в `.local-state/`. Фронт стартует отдельно через `cd web && npm run dev`.

### Contracts (в `contracts/`)

```bash
npm run compile
npm run test                 # 35 тестов
npm run test:gas             # с gas reporter
npm run coverage             # solidity-coverage
npm run node                 # hardhat node на :8545
npm run deploy:local
npm run deploy:arbitrum      # также :arbitrumSepolia
npm run export-abi           # пишет JSON в backend/app/services/abi/
npx hardhat test test/CTFExchange.test.ts            # один файл
npx hardhat verify --network arbitrum <addr> <args>  # верификация
```

Деплои сохраняются в `contracts/deployments/<network>.json`.

### Backend (в `backend/`)

```bash
docker compose up -d                                          # postgres + redis
uv sync                                                       # зависимости
uv run alembic upgrade head                                   # миграции
uv run litestar --app app.main:app run --host 0.0.0.0 --port 8000
uv run pytest                                                 # все тесты
uv run pytest tests/test_eip712.py -v                         # один файл
uv run pytest tests/test_eip712.py::test_name -v              # один тест
uv run ruff check app/                                        # lint
uv run ruff format app/                                       # format
uv run mypy app/                                              # type-check (non-strict)
```

Swagger UI на `http://localhost:8000/schema/swagger`.

Backend требует ABI в `app/services/abi/{ConditionalTokens,CTFExchange,MockUSDC}.json`. После любого изменения контрактов выполнить `npm run export-abi` в `contracts/`.

### Web (в `web/`)

```bash
npm install
npm run dev      # vite на :5173
npm run build    # tsc -b && vite build
npm run preview
```

### Полная очистка и пересборка после изменения контрактов

```bash
./scripts/teardown.sh
docker compose -f backend/docker-compose.yml down -v
cd contracts && rm -rf cache typechain-types artifacts && cd ..
./scripts/setup-local.sh
```

### Перед объявлением задачи завершённой

Прогнать соответствующие команды по затронутым компонентам. Для контрактов - `npm run compile && npm run test`. Для backend - `uv run ruff check app/ && uv run pytest`. Для web - `npm run build`. Замечания устранить до завершения.

## Project Structure

```
contracts/
  contracts/
    ConditionalTokens.sol       ERC1155-style YES/NO registry, USDC collateral
    CTFExchange.sol             EIP-712 ордера, три entry point settlement
    MockUSDC.sol                6-decimal USDC для локалки
  test/                         Hardhat тесты (35 шт)
  scripts/                      deploy, export-abi, create-market, report-payout, fund-users
  tasks/                        Hardhat task export-abi
  deployments/<network>.json    адреса задеплоенных контрактов

backend/
  app/
    main.py                     Litestar app + lifespan c фоновыми тасками
    core/config.py              msgspec Settings из env
    api/
      markets.py                MarketsController + AdminController
      orders.py                 OrdersController + SmartOrdersController
      orderbook.py              агрегированный bids/asks
      portfolio.py              позиции + balance по адресу
      websockets.py             /ws/market/* и /ws/user/*
    services/
      matching_engine.py        price-time priority, NORMAL/MINT/MERGE
      order_manager.py          CRUD ордеров (Redis или Postgres)
      order_validator.py        EIP-712 sig, nonce, balance, order types
      settlement.py             queue → Web3 fillOrder/Mint/Merge
      smart_router.py           multi-level execution, slippage
      block_monitor.py          auto-expire по timestamp
      event_listener.py         on-chain OrderFilled/OrderCancelled_ → DB
      event_publisher.py        Redis pub/sub для WS
      heartbeat_manager.py      market maker liveness
      balance_reservation.py    резерв USDC под открытые ордера
      postgres_store.py         альтернативный store без Redis
      store_factory.py          выбор store по ORDER_STORE_BACKEND
      web3_client.py            async обёртка над контрактами
      abi/                      JSON ABI экспортируются из contracts/
    db/
      database.py               async engine + session factory
      models.py                 SQLAlchemy ORM
      redis_client.py           async Redis pool
    models/schemas.py           msgspec DTO
    utils/
      eip712.py                 хеширование Order и OrderCancel
      pricing.py                derive yes/no prices
      admin_auth.py             Bearer token guard
    workers/                    фоновые таски
  migrations/                   Alembic
  tests/                        pytest, юнит и интеграционные
  docker-compose.yml            postgres + redis для локалки

web/
  src/
    main.tsx                    WagmiProvider + QueryClient + RainbowKit
    App.tsx                     Layout + routing
    lib/
      wagmi.ts                  config (hardhat | arbitrum | sepolia)
      config.ts                 адреса контрактов, форматтеры
      api.ts                    REST клиент
      eip712.ts                 типы для подписи Order и OrderCancel
      abi.ts                    ERC20, CTF, Exchange ABI
    components/                 Orderbook, PlaceOrderForm, MyOrders
    pages/                      MarketsPage, MarketDetailPage, PortfolioPage, AdminPage

examples/market-maker/          grid_maker.py, inventory_maker.py, taker_bot.py
scripts/                        setup-local.sh, teardown.sh, resolve-demo.sh, seed-demo.mjs
.local-state/                   PID, логи, deploy output, demo-markets.json
```

## Архитектура - то, что распределено по нескольким файлам

### Order lifecycle (центральный поток)

1. Maker подписывает EIP-712 `Order(salt, maker, tokenId, makerAmount, takerAmount, side, expiration, nonce)` в браузере через wagmi `useSignTypedData` (`web/src/lib/eip712.ts`). Приватный ключ не покидает кошелёк
2. `POST /api/orders` → `OrderValidator` (`app/services/order_validator.py`) проверяет EIP-712 подпись против domain (`app/utils/eip712.py`), nonce, balance, allowance, правила типа ордера (GTC/GTD/MARKET/FOK/IOC/POST_ONLY)
3. `OrderManager` (`app/services/order_manager.py`) пишет в Postgres и в Redis ZSET или `PostgresOrderStore` (выбор по `ORDER_STORE_BACKEND`). `store_factory.py` возвращает нужную реализацию
4. `MatchingEngine` (`app/services/matching_engine.py`) опрашивает каждые ~100ms с price-time priority и выдаёт матчи в трёх режимах
   - `NORMAL` - встречные BUY/SELL по одному outcome
   - `MINT` - два BUY с разных outcome, цены строго в сумме 1.0, через `splitPosition` в CTF
   - `MERGE` - два SELL с разных outcome, цены строго в сумме 1.0, через `mergePositions`
   Инвариант `sum == 1.0` это строгое целочисленное равенство на 6-decimal USDC, а не float tolerance
5. `Settlement Worker` (`app/services/settlement.py`) забирает матчи из очереди и шлёт `fillOrder` / `fillOrderMint` / `fillOrderMerge` в `CTFExchange`. Идемпотентность через чтение on-chain `filledAmount` перед повторной отправкой
6. `Event Listener` (`app/services/event_listener.py`) опрашивает блоки Arbitrum каждые `EVENT_POLL_INTERVAL_SEC`, читает `OrderFilled` / `OrderCancelled_` и сверяет с БД. Last block в Redis (`events:last_block`). Чтобы переиграть, удалить ключ и установить `EVENT_START_BLOCK`

### Background tasks

Стартуют внутри Litestar `lifespan` (`app/main.py`) как `asyncio.Task` - Matching Engine, Settlement Worker, Block Monitor (auto-expire по timestamp каждые 15s), Event Listener, Heartbeat Worker. Шарят состояние через Redis и SQLAlchemy async session factory.

### Два взаимозаменяемых order store

`ORDER_STORE_BACKEND=redis` (по умолчанию, ZSET, sub-ms reads) или `postgres` (`app/services/postgres_store.py`, SQL `ORDER BY price LIMIT` с индексом `ix_orders_book`). Pub/sub шина событий всегда Redis независимо от выбора store.

### WebSocket feeds

- `/ws/market/{market_id}/{outcome}` - публичный orderbook + trades
- `/ws/user/{address}` - приватный user feed + heartbeat для market makers. Maker шлёт `"heartbeat"` каждые `HEARTBEAT_TIMEOUT_SEC/2`. Если пауза превышает `HEARTBEAT_TIMEOUT_SEC`, `HeartbeatWorker` отменяет открытые ордера этого maker'а

### Контракты

- `ConditionalTokens.sol` - ERC1155-like YES/NO registry, USDC collateral. `prepareCondition`, `splitPosition`, `mergePositions`, `redeemPositions`, admin-only `reportPayout`
- `CTFExchange.sol` - EIP-712 order book settlement. Три entry point (`fillOrder`, `fillOrderMint`, `fillOrderMerge`). Anti-replay через per-user `nonce` + `filledAmount`. OpenZeppelin `AccessControl` (`ADMIN_ROLE`, `OPERATOR_ROLE`), `Pausable`
- `MockUSDC.sol` - 6-decimal stand-in для локалки

### Trust boundaries

- Admin (Bearer `ADMIN_API_TOKEN` для backend, `DEFAULT_ADMIN_ROLE` on-chain) создаёт рынки, вызывает `reportPayout`
- Operator (`OPERATOR_ROLE`, отдельный hot wallet) единственный кто вызывает fill entry points. Может цензурить, не может красть, так как нужны EIP-712 подписи maker'ов
- Maker подписывает свои ордера и cancellation EIP-712 на клиенте. Если backend недоступен, может вызвать `cancelOrder` или `incrementNonce` напрямую на контракте

Cancellation подписана EIP-712. `DELETE /api/orders/{id}` требует подпись `OrderCancel(orderId, maker, timestamp)`, валидна `MAX_CANCEL_AGE_SEC` (default 5 минут).

### Прямые контракт-вызовы из web без backend

Два пути идут мимо backend через wagmi `writeContract` - USDC `approve` и `CTF.redeemPositions`. Trading и cancellation идут через backend, который отправляет on-chain транзакцию операторским кошельком.

## Code requirements

### Версии и пины

- Python `>=3.13` (`backend/pyproject.toml`)
- Node.js `20+` (для Hardhat и Vite)
- Solidity `0.8.27` с `viaIR: true`, optimizer `runs: 200`, `evmVersion: "cancun"` (`contracts/hardhat.config.ts`)
- TypeScript `^5.7` в `contracts/` и `web/`
- Hardhat `^2.22.17`, OpenZeppelin contracts `^5.1.0`, ethers `^6.13`
- Litestar `>=2.13`, SQLAlchemy `>=2.0` async, asyncpg `>=0.29`, redis `>=5.0`, web3 `>=7.0`, msgspec `>=0.18`
- React `^19`, wagmi `^2.13`, viem `^2.21`, RainbowKit `^2.2`, Vite `^6.0`

Точные пины держатся в `package.json` и `pyproject.toml`. Дополнительные точные пины не вводятся, новые зависимости ориентировать по соседним записям.

### Форматирование

- Python через `ruff` (line-length 100, target `py313`). Запускать `uv run ruff format app/` и `uv run ruff check app/` перед завершением задачи
- Solidity через формат hardhat (без отдельного prettier). Длина строки разумная, не строгая
- TypeScript/React без принудительного форматтера в текущем сетапе. Не вводить новый без запроса

### Импорты

- Python - сначала stdlib, затем сторонние, затем `app.*`. `ruff` правило `I` это форсит
- TypeScript в `web/` - относительные через `./lib/`, `./components/`, абсолютных алиасов не введено
- Hardhat scripts - относительные импорты из `../typechain-types` и `./utils`

### Именование

- Python модули и функции - `snake_case`. Классы - `PascalCase`. Константы - `UPPER_SNAKE`
- Solidity контракты и interface - `PascalCase`. Функции - `camelCase`. Constants - `UPPER_SNAKE`. События - `PascalCase` с суффиксом `_` где нужно избежать коллизий (`OrderCancelled_`)
- TypeScript/React - компоненты `PascalCase`, хуки `useCamelCase`, файлы компонентов под имя компонента
- Тестовые функции pytest - `test_<unit>_<scenario>`. Hardhat тесты в `describe/it`, текст человекочитаемый
- Демо-аккаунты через стандартный hardhat mnemonic, индексы 0 deployer, 1 admin, 2 operator, 3 demo user, 4 maker

### Errors & Events

- Доменные ошибки backend поднимаются как `HTTPException` или `ValidationException` из Litestar. Бизнес-валидаторы в `app/services/order_validator.py` возвращают объяснимое сообщение через `OrderValidationError`
- Контрактные ошибки определены как custom errors в `CTFExchange.sol` и `ConditionalTokens.sol`. Не использовать `require(..., "string")`, использовать custom error
- WS-события и pub/sub каналы описаны в `app/services/event_publisher.py` (`pub:orderbook:*`, `pub:trades:*`, `pub:user:*`). Типы событий `order.new`, `order.update`, `order.cancel`, `order.expired`, `trade.new`
- On-chain события `OrderFilled`, `OrderCancelled_`, `ConditionResolution`, `PositionSplit`, `PositionsMerged`, `PayoutRedemption`

## Documentation Standards

Каждый новый публичный модуль, класс, функция, ошибка, событие и тип в production коде получает документацию. Не доводить задним числом старый стабилизированный код, если фикс не меняет описанное поведение.

- Python модуль - docstring в верху файла одним абзацем
- Python класс или функция - docstring в первой строке с назначением. Параметры и возвращаемое значение описывать, если они не очевидны из сигнатуры и типов
- Solidity контракт - NatSpec `@title`, `@notice`, `@dev`. Функции - `@notice` и `@param`/`@return` для публичных. Custom errors - `@notice`
- React компонент - комментарий описывает назначение и props, если они не очевидны
- Длинные комментарии не разбивать так, чтобы grep по тегу терял smyсл

Где документация не нужна

- Тестовые файлы (`backend/tests/`, `contracts/test/`)
- Внутренние моки и dev утилиты в `scripts/`
- Стабилизированный код без изменения поведения

## Testing

### Фреймворки

- Backend - `pytest` + `pytest-asyncio` в `asyncio_mode = auto`. Запуск через `uv run pytest`
- Contracts - Hardhat + Chai + Mocha, TypeChain v6 для типов. Запуск через `npm run test`
- Coverage для контрактов - `solidity-coverage`. Запуск через `npm run coverage`

### Расположение тестов

- Backend - `backend/tests/`. Юнит-тесты на EIP-712, OrderValidator, pricing
- Contracts - `contracts/test/`. End-to-end жизненный цикл рынка, EIP-712 compat с Python, ConditionalTokens, CTFExchange
- Совместимость с backend - `contracts/test/PythonCompatible.test.ts` и `EIP712Compat.test.ts` проверяют что хеши совпадают с `backend/app/utils/eip712.py`

### Добавление новых тестов

- Дописывать в существующий файл по тестируемому модулю
- Если файла нет, создать новый по принятому шаблону соседних
- Не дописывать тестовые функции в базовые классы и фикстуры

### Требования к покрытию

- Новый и изменённый код в production обязан иметь тесты на каждую новую строку и ветку
- Позитивные тесты проверяют наблюдаемые эффекты - возвращённое значение, обновлённое состояние БД, отправленное событие WS, on-chain emit
- Негативные тесты проверяют конкретный тип ошибки или конкретный revert selector

### Снапшоты и бенчмарки

- Gas snapshot для контрактов получается через `REPORT_GAS=true npm run test` (или `npm run test:gas`). При изменении hot path в контрактах регенерировать и приложить
- Coverage отчёт в `coverage/` после `npm run coverage`

### Тестовые аккаунты

| Роль          | Адрес         | Приватный ключ |
|---------------|---------------|----------------|
| Deployer      | 0xf39F...92266 | 0xac0974... |
| Admin         | 0x7099...79C8 | 0x59c699... |
| Operator      | 0x3C44...93BC | 0x5de411... |
| Demo user     | 0x90F7...b906 | 0x7c8521... |
| Market maker  | 0x15d3...6A65 | 0x47e179... |

Все из стандартного hardhat mnemonic `test test test test test test test test test test test junk`.

## Dependencies

Backend

- `litestar[standard]` - HTTP/WS framework на msgspec
- `msgspec` - сериализация и DTO, без Pydantic
- `sqlalchemy[asyncio]` + `asyncpg` - async ORM поверх Postgres
- `alembic` - миграции
- `redis[hiredis]` - orderbook ZSET и pub/sub
- `web3` + `eth-account` + `eth-utils` + `eth-abi` - RPC, EIP-712 хеши, ABI codec
- `uvloop` - event loop для производительности
- `structlog` - структурное логирование
- `httpx` - HTTP клиент

Contracts

- `hardhat` + `@nomicfoundation/hardhat-toolbox` - сборка, тесты, deploy
- `@nomicfoundation/hardhat-verify` - верификация на Arbiscan
- `@openzeppelin/contracts` - AccessControl, Pausable, ERC1155, ReentrancyGuard
- `ethers` v6 - deploy и тестовые скрипты
- `typechain` + `@typechain/ethers-v6` - типы для TS

Web

- `wagmi` + `viem` - Ethereum клиент и React hooks
- `@rainbow-me/rainbowkit` - wallet connect UI
- `@tanstack/react-query` - async state (требование wagmi)
- `react-router-dom` v7 - routing

При добавлении новой зависимости обновить этот раздел.

## Conventions

- Все USDC-суммы целочисленные с 6 decimals везде (DB, API, контракты). Float запрещён для сумм
- Проверка "sum of prices == 1.0" для MINT/MERGE - строгое целочисленное равенство, не float tolerance
- Backend использует msgspec для DTO (`app/models/schemas.py`), не Pydantic. Litestar настроен на msgspec end-to-end
- Backend async по умолчанию (asyncpg, redis.asyncio, web3.py async, uvloop)
- Большая часть существующих доков и inline комментариев на русском. Идентификаторы и user-facing строки на английском. Соблюдать язык окружения при правках
- Репозиторий под git, основная ветка `main`. Корневой `.gitignore` агрегированный, отдельные `.gitignore` в `backend/` и `contracts/` оставлены для работы внутри подкаталогов

## Локализация и контекст

- Основная локация - Северная Европа. Это влияет на форматы дат (`YYYY-MM-DD`), часовой пояс по умолчанию UTC, валюты USDC/USD/EUR в примерах, имена и географию в seed-данных
- При генерации демо-данных избегать локалей вне сценария

## Keeping this file up to date

После задачи, которая меняет соглашения, структуру или процессы, обновлять этот файл.

- Новые модули или директории - обновить `Project Structure`
- Новые зависимости - в `Dependencies`
- Изменения именования, тестовых паттернов, версий, форматирования - в соответствующий раздел
- Бамп версии Python или Node
  1. Обновить версию в `pyproject.toml` или `package.json`
  2. Заменить точные пины во всех файлах проекта, не трогая диапазонные и сторонние
  3. Обновить раздел "Версии и пины"
  4. Прогнать билд, тесты, форматирование
- Новые контракты ошибок и WS-событий - в `Errors & Events`
- Изменения CI и команд - в `Build & Verification Commands`
- Новые тестовые хелперы и аккаунты - в `Testing`
- Изменения политики после релиза или аудита - в `Post-release policy`

В этот файл не заносить заметки по текущей задаче и временные пометки, только стабильные многоразовые инструкции. Источник правды по универсальным правилам - `PROJECT_GUIDELINES.md`.
