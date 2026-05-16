# Local development scripts

Скрипты для запуска всего стека одной командой.

## Что нужно установлено заранее

- Node.js 20+ (для Hardhat)
- npm
- Docker (для Postgres + Redis)
- uv — Python менеджер пакетов: `curl -LsSf https://astral.sh/uv/install.sh | sh`

## Полный запуск

```bash
./scripts/setup-local.sh
```

Что делает (по шагам):

1. Запускает локальную hardhat node на `:8545`
2. Деплоит контракты (ConditionalTokens, CTFExchange, MockUSDC)
3. Экспортирует ABI в `backend/app/services/abi/`
4. Генерирует `backend/.env` и `web/.env` с правильными адресами
5. Поднимает Postgres + Redis через `docker compose`
6. Накатывает Alembic миграции
7. Запускает backend на `:8000`
8. Создаёт три демо-рынка через API
9. Минтит 10000 USDC демо-юзеру, maker-аккаунту и нескольким signers, делает approve, инициализирует позиции (demo user — 100 YES/NO на первом рынке, maker — 500 YES/NO на каждом из трёх)
10. Запускает по одному процессу `grid_maker.py` на каждый рынок (3 процесса), чтобы стаканы были живыми и в них можно было покупать сразу после старта

После завершения:

```bash
cd web && npm run dev
# открыть http://localhost:5173
```

## MetaMask setup для локальной разработки

1. Добавить сеть:
   - RPC URL: `http://127.0.0.1:8545`
   - Chain ID: `31337`
   - Currency: ETH

2. Импортировать demo user account (из вывода setup-local.sh):
   - Адрес: `0x90F79bf6EB2c4f870365E785982E1f101E93b906`
   - Приватный ключ: `0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6`

Этот аккаунт уже имеет:
- 10,000 USDC (mock)
- Approve на Exchange и CTF
- 100 YES + 100 NO позиций на первом рынке

## Резолюция рынка

```bash
./scripts/resolve-demo.sh YES   # резолвит первый демо-рынок как YES wins
./scripts/resolve-demo.sh NO    # NO wins

# Или конкретный рынок:
./scripts/resolve-demo.sh mkt_xxxxx YES
```

После резолюции пользователи могут redeem на странице `/portfolio`.

## Остановка всего

```bash
./scripts/teardown.sh
```

Останавливает hardhat node, backend, docker compose.

## Сценарий end-to-end демо

```bash
# 1. Поднять весь стек (включая 3 market maker процесса)
./scripts/setup-local.sh

# 2. Открыть фронт в одном терминале
cd web && npm run dev

# 3. В MetaMask импортировать demo user
# (адрес и ключ выведены setup-local.sh)

# 4. Открыть http://localhost:5173
# 5. Connect Wallet → выбрать MetaMask → импортированный аккаунт

# 6. Зайти на любой из рынков
#    Стакан уже заполнен квотами от grid_maker (BID и ASK с обеих сторон)
#    Можно покупать сразу: BUY YES @ best ask → ордер сматчится с maker'ом

# 7. (опционально) Открыть другой браузер / incognito и торговать с другого аккаунта

# 8. Резолвить рынок
./scripts/resolve-demo.sh YES

# 9. На /portfolio нажать Redeem YES — получите USDC за выигрышные токены
```

Проверить что maker работает:
```bash
tail -f .local-state/maker-0.log
# Должны быть строки "placed.bid" / "placed.ask" каждые 15 секунд
```

## Доступные через setup demo-аккаунты

| Роль | Адрес | Приватный ключ |
|---|---|---|
| Deployer | 0xf39F...92266 | 0xac0974... |
| Admin | 0x7099...79C8 | 0x59c699... |
| Operator | 0x3C44...93BC | 0x5de411... |
| Demo user | 0x90F7...b906 | 0x7c8521... |
| Market maker | 0x15d3...6A65 | 0x47e179... |

Все стандартные mnemonic hardhat: `test test test test test test test test test test test junk`

## Хранилище состояния

`/.local-state/` содержит:
- `hardhat.log`, `hardhat.pid`
- `deploy.log`
- `backend.log`, `backend.pid`
- `compose.log`
- `fund.log`
- `demo-markets.json` — список созданных рынков (для resolve-demo.sh)
- `maker.pids` — pid-ы всех запущенных market maker процессов
- `maker-0.log`, `maker-1.log`, `maker-2.log` — логи каждого инстанса бота

## Troubleshooting

**Hardhat node не запустился**
```bash
tail -50 .local-state/hardhat.log
```

**Backend не отвечает на :8000**
```bash
tail -50 .local-state/backend.log
# Часто причина — Postgres не успел подняться. Перезапустить:
./scripts/teardown.sh && ./scripts/setup-local.sh
```

**Изменили контракты — нужно полностью перезапустить**
```bash
./scripts/teardown.sh
docker compose -f backend/docker-compose.yml down -v   # удалить данные postgres
./scripts/setup-local.sh
```

**Стакан пустой / maker не котирует**
```bash
# Посмотреть статус процессов
cat .local-state/maker.pids
ps -p $(cat .local-state/maker.pids | tr '\n' ',' | sed 's/,$//')

# Логи конкретного инстанса (0 = первый рынок)
tail -50 .local-state/maker-0.log

# Самая частая причина — backend не успел подняться когда стартовал maker.
# Перезапуск только maker-процессов без полного teardown:
pkill -f grid_maker.py
./scripts/setup-local.sh  # повторный запуск идемпотентен
```

**TypeError в hardhat scripts**
Hardhat использует ts-node, иногда кеш TypeScript нужно сбросить:
```bash
cd contracts && rm -rf cache typechain-types && npx hardhat compile
```
