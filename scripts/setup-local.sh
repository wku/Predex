#!/usr/bin/env bash
#
# Локальная инициализация всего стека CTF CLOB.
#
# Что делает
# 1. Запускает hardhat node в фоне (порт 8545)
# 2. Деплоит контракты (CTF, Exchange, MockUSDC)
# 3. Экспортирует ABI в backend
# 4. Генерирует .env для backend и web
# 5. Поднимает Postgres + Redis через docker compose
# 6. Накатывает Alembic миграции
# 7. Запускает backend (порт 8000)
# 8. Создаёт демо-рынки через API
# 9. Минтит USDC и approve тестовым пользователям
# 10. Делает initial split позиций для одного из аккаунтов
#
# После завершения вы можете:
# - Открыть web/ и подключить MetaMask к localhost:8545
# - Использовать demo accounts (приватные ключи внизу)
# - Резолвить рынки через web/admin или CLI
#
# Остановить: ./scripts/teardown.sh

set -euo pipefail

# Цвета
BLUE='\033[0;34m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
NC='\033[0m'

log() { echo -e "${BLUE}[deploy]${NC} $*"; }
ok()  { echo -e "${GREEN}[done]${NC} $*"; }
warn(){ echo -e "${YELLOW}[warn]${NC} $*"; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTRACTS="$ROOT/contracts"
BACKEND="$ROOT/backend"
WEB="$ROOT/web"
SCRIPTS="$ROOT/scripts"
STATE_DIR="$ROOT/.local-state"
mkdir -p "$STATE_DIR"

# Hardhat default accounts (deterministic mnemonic "test test test ... junk")
DEPLOYER_PK="0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"  # 0xf39F...
ADMIN_PK="0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"     # 0x7099...
OPERATOR_PK="0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a" # 0x3C44...
DEMO_USER_PK="0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6" # 0x90F7...
MAKER_PK="0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a"    # 0x15d3... signers[4]
ADMIN_API_TOKEN="local-admin-token"

DEPLOYER="0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"
ADMIN_ADDR="0x70997970C51812dc3A010C7d01b50e0d17dc79C8"
OPERATOR_ADDR="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"
DEMO_USER="0x90F79bf6EB2c4f870365E785982E1f101E93b906"
MAKER_ADDR="0x15d34AAf54267DB7D7c367839AAf71A00a2C6A65"  # signers[4]

cd "$ROOT"

# ============================================================
# Sanity checks
# ============================================================

log "Checking prerequisites..."

command -v node >/dev/null  || { echo "node required"; exit 1; }
command -v npm >/dev/null   || { echo "npm required"; exit 1; }
command -v docker >/dev/null || { echo "docker required for postgres/redis"; exit 1; }
command -v uv >/dev/null    || {
  warn "uv not installed. Install: curl -LsSf https://astral.sh/uv/install.sh | sh"
  exit 1
}

# ============================================================
# Step 1: Hardhat node
# ============================================================

if pgrep -f "hardhat node" > /dev/null; then
  warn "Hardhat node already running, skipping start"
else
  log "Step 1/10: Starting hardhat node on :8545..."
  cd "$CONTRACTS"
  if [ ! -d node_modules ]; then
    npm install --silent
  fi
  nohup npx hardhat node > "$STATE_DIR/hardhat.log" 2>&1 &
  echo $! > "$STATE_DIR/hardhat.pid"

  # Ждём пока node поднимется
  for i in $(seq 1 30); do
    if curl -s -X POST -H "Content-Type: application/json" \
       --data '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' \
       http://127.0.0.1:8545 > /dev/null 2>&1; then
      ok "Hardhat node ready (pid $(cat $STATE_DIR/hardhat.pid))"
      break
    fi
    sleep 1
  done
fi

# ============================================================
# Step 2: Deploy contracts
# ============================================================

# Локально для простоты используем один аккаунт как deployer/admin/feeReceiver.
# Operator отдельный (он будет matching engine'ом)
log "Step 2/10: Deploying contracts..."
cd "$CONTRACTS"
if ! ADMIN_ADDRESS=$DEPLOYER \
  OPERATOR_ADDRESS=$OPERATOR_ADDR \
  FEE_RECEIVER_ADDRESS=$DEPLOYER \
  npx hardhat run scripts/deploy.ts --network localhost > "$STATE_DIR/deploy.log" 2>&1; then
  echo
  echo "Deployment failed. Last 40 lines of $STATE_DIR/deploy.log:"
  echo "------------------------------------------------------------"
  tail -n 40 "$STATE_DIR/deploy.log"
  echo "------------------------------------------------------------"
  exit 1
fi

DEPLOY_FILE="$CONTRACTS/deployments/localhost.json"
if [ ! -f "$DEPLOY_FILE" ]; then
  echo "Deployment did not produce $DEPLOY_FILE"
  tail -n 40 "$STATE_DIR/deploy.log"
  exit 1
fi

# Парсим адреса (jq не везде есть, используем node)
CTF_ADDR=$(node -e "console.log(require('$DEPLOY_FILE').contracts.ConditionalTokens)")
EXCHANGE_ADDR=$(node -e "console.log(require('$DEPLOY_FILE').contracts.CTFExchange)")
USDC_ADDR=$(node -e "console.log(require('$DEPLOY_FILE').contracts.USDC)")
ok "CTF=$CTF_ADDR Exchange=$EXCHANGE_ADDR USDC=$USDC_ADDR"

# ============================================================
# Step 3: Export ABI
# ============================================================

log "Step 3/10: Exporting ABI to backend..."
cd "$CONTRACTS"
npx hardhat export-abi > /dev/null 2>&1
ok "ABI exported"

# ============================================================
# Step 4: Generate .env files
# ============================================================

log "Step 4/10: Generating .env files..."

cat > "$BACKEND/.env" <<EOF
DATABASE_URL=postgresql+asyncpg://ctf:ctf@localhost:5432/ctf_clob
REDIS_URL=redis://localhost:6379/0

WEB3_RPC_URL=http://localhost:8545
CHAIN_ID=31337

CTF_ADDRESS=$CTF_ADDR
EXCHANGE_ADDRESS=$EXCHANGE_ADDR
USDC_ADDRESS=$USDC_ADDR

OPERATOR_PRIVATE_KEY=$OPERATOR_PK
ADMIN_PRIVATE_KEY=$DEPLOYER_PK
ADMIN_API_TOKEN=$ADMIN_API_TOKEN

HOST=0.0.0.0
PORT=8000
LOG_LEVEL=INFO

MATCHING_INTERVAL_MS=200
SETTLEMENT_ENABLED=true
EVENT_LISTENER_ENABLED=true
EVENT_POLL_INTERVAL_SEC=10
HEARTBEAT_ENABLED=false
ORDER_STORE_BACKEND=redis
BLOCK_POLL_INTERVAL_SEC=10
RATE_LIMIT_ENABLED=false

MAKER_FEE_BPS=0
TAKER_FEE_BPS=50

CORS_ALLOW_ORIGINS=http://localhost:5173,http://localhost:3000
EOF

cat > "$WEB/.env" <<EOF
VITE_API_BASE_URL=http://localhost:8000
VITE_WS_URL=ws://localhost:8000
VITE_CHAIN_ID=31337
VITE_RPC_URL=http://localhost:8545
VITE_EXCHANGE_ADDRESS=$EXCHANGE_ADDR
VITE_CTF_ADDRESS=$CTF_ADDR
VITE_USDC_ADDRESS=$USDC_ADDR
VITE_ADMIN_TOKEN=$ADMIN_API_TOKEN
VITE_WALLET_CONNECT_PROJECT_ID=local-demo
EOF
ok ".env files written"

# ============================================================
# Step 5: Docker compose (postgres + redis)
# ============================================================

log "Step 5/10: Starting Postgres + Redis..."
cd "$BACKEND"
docker compose up -d > "$STATE_DIR/compose.log" 2>&1 || docker-compose up -d > "$STATE_DIR/compose.log" 2>&1
sleep 4
ok "Infrastructure up"

# ============================================================
# Step 6: Alembic
# ============================================================

log "Step 6/10: Running Alembic migrations..."
cd "$BACKEND"
if [ ! -d .venv ]; then
  uv sync --quiet 2>&1 | tail -3
fi
uv run alembic upgrade head 2>&1 | tail -3
ok "DB migrated"

# ============================================================
# Step 7: Backend
# ============================================================

if curl -s http://localhost:8000/health > /dev/null 2>&1; then
  warn "Backend already running on :8000, skipping"
else
  log "Step 7/10: Starting backend on :8000..."
  cd "$BACKEND"

  # Установка зависимостей отдельно, чтобы первый запуск не упирался в timeout
  # ready-check'а из-за долгого uv sync. На повторных запусках это no-op.
  if [ ! -d .venv ]; then
    log "  Running uv sync (first time, may take a minute)..."
    if ! uv sync > "$STATE_DIR/uv-sync.log" 2>&1; then
      echo
      echo "uv sync failed. Tail of $STATE_DIR/uv-sync.log:"
      echo "------------------------------------------------------------"
      tail -n 40 "$STATE_DIR/uv-sync.log"
      echo "------------------------------------------------------------"
      exit 1
    fi
  fi

  nohup uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 > "$STATE_DIR/backend.log" 2>&1 &
  echo $! > "$STATE_DIR/backend.pid"

  BACKEND_READY=false
  for i in $(seq 1 60); do
    if curl -s http://localhost:8000/health > /dev/null 2>&1; then
      BACKEND_READY=true
      break
    fi
    # Если процесс умер — дальше ждать бессмысленно
    if ! kill -0 "$(cat $STATE_DIR/backend.pid)" 2>/dev/null; then
      break
    fi
    sleep 1
  done

  if [ "$BACKEND_READY" != "true" ]; then
    echo
    echo "Backend failed to start. Last 60 lines of $STATE_DIR/backend.log:"
    echo "------------------------------------------------------------"
    tail -n 60 "$STATE_DIR/backend.log"
    echo "------------------------------------------------------------"
    exit 1
  fi
  ok "Backend ready (pid $(cat $STATE_DIR/backend.pid))"
fi

# ============================================================
# Step 8: Seed demo markets
# ============================================================

log "Step 8/10: Creating demo markets..."
if ! node "$SCRIPTS/seed-demo.mjs"; then
  echo
  echo "Demo market creation failed."
  echo "Backend log tail (.local-state/backend.log):"
  echo "------------------------------------------------------------"
  tail -n 40 "$STATE_DIR/backend.log"
  echo "------------------------------------------------------------"
  exit 1
fi
ok "Demo markets created"

# ============================================================
# Step 9: Fund users + approve
# ============================================================

if [ "${INTEGRATION_MODE:-0}" = "1" ]; then
  log "Step 9/10: INTEGRATION_MODE=1 — пропускаем демо-юзера (fund-actors.ts сам всё распределит)"
else
log "Step 9/10: Funding demo users and approving..."
cd "$CONTRACTS"
if ! USDC_ADDR=$USDC_ADDR \
  EXCHANGE_ADDR=$EXCHANGE_ADDR \
  CTF_ADDR=$CTF_ADDR \
  DEMO_USER=$DEMO_USER \
  npx hardhat run scripts/fund-users.ts --network localhost > "$STATE_DIR/fund.log" 2>&1; then
  echo
  echo "Funding failed. Last 40 lines of $STATE_DIR/fund.log:"
  echo "------------------------------------------------------------"
  tail -n 40 "$STATE_DIR/fund.log"
  echo "------------------------------------------------------------"
  exit 1
fi
ok "Users funded"
fi

# ============================================================
# Step 10: Market maker bots
# ============================================================

if [ "${SKIP_MAKERS:-0}" = "1" ]; then
  log "Step 10/10: SKIP_MAKERS=1 — пропускаем запуск ботов (поднимет вызывающий скрипт)"
else

MAKER_DIR="$ROOT/examples/market-maker"
log "Step 10/10: Starting market maker bots..."

# Очищаем старые maker-процессы если были
if [ -f "$STATE_DIR/maker.pids" ]; then
  while read -r pid; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done < "$STATE_DIR/maker.pids"
  rm -f "$STATE_DIR/maker.pids"
fi

# Зависимости maker'а
cd "$MAKER_DIR"
if [ ! -d .venv ]; then
  uv sync --quiet 2>&1 | tail -3
fi

# Читаем созданные рынки
MARKETS_FILE="$STATE_DIR/demo-markets.json"
if [ ! -f "$MARKETS_FILE" ]; then
  warn "demo-markets.json not found, skipping market makers"
else
  MARKET_COUNT=$(node -e "console.log(require('$MARKETS_FILE').length)")
  log "  Spawning $MARKET_COUNT maker processes (one per market)..."

  > "$STATE_DIR/maker.pids"
  for i in $(seq 0 $((MARKET_COUNT - 1))); do
    MKT_ID=$(node -e "console.log(require('$MARKETS_FILE')[$i].market_id)")

    API_BASE_URL="http://localhost:8000" \
      WEB3_RPC_URL="http://localhost:8545" \
      CHAIN_ID="31337" \
      EXCHANGE_ADDRESS="$EXCHANGE_ADDR" \
      CTF_ADDRESS="$CTF_ADDR" \
      USDC_ADDRESS="$USDC_ADDR" \
      MAKER_PRIVATE_KEY="$MAKER_PK" \
      MARKET_ID="$MKT_ID" \
      SPREAD_BPS="200" \
      ORDER_SIZE="5000000" \
      NUM_LEVELS="3" \
      LEVEL_STEP_BPS="100" \
      REFRESH_INTERVAL_SEC="15" \
      ORDER_EXPIRATION_SEC="600" \
      nohup uv run python grid_maker.py > "$STATE_DIR/maker-$i.log" 2>&1 &

    PID=$!
    echo "$PID" >> "$STATE_DIR/maker.pids"
    log "    maker[$i] pid=$PID market=${MKT_ID:0:20}..."
  done

  sleep 2
  ok "Market makers running (pids in $STATE_DIR/maker.pids)"
fi

fi  # end of SKIP_MAKERS

# ============================================================
# Done
# ============================================================

cat <<EOF

════════════════════════════════════════════════════════════
Local stack ready
════════════════════════════════════════════════════════════

Endpoints
  Hardhat RPC : http://localhost:8545
  Backend API : http://localhost:8000  (Swagger: /schema/swagger)
  Web UI      : run 'cd web && npm run dev' → http://localhost:5173

Contracts (chain 31337)
  ConditionalTokens : $CTF_ADDR
  CTFExchange       : $EXCHANGE_ADDR
  MockUSDC          : $USDC_ADDR

Admin
  Bearer token      : $ADMIN_API_TOKEN
  Admin address     : $ADMIN_ADDR

Test accounts (import in MetaMask)
  Demo user         : $DEMO_USER
    private key     : $DEMO_USER_PK
    has 10,000 USDC, approved on Exchange & CTF
    has 100 YES + 100 NO on first market

  Market maker      : $MAKER_ADDR
    private key     : $MAKER_PK
    quoting all markets via grid_maker.py

Market makers
  Status            : running ($([ -f "$STATE_DIR/maker.pids" ] && wc -l < "$STATE_DIR/maker.pids" || echo 0) processes)
  Logs              : $STATE_DIR/maker-*.log
  Refresh interval  : 15s (orders re-quoted every cycle)

Files
  Logs              : $STATE_DIR/
  Deployment        : $CONTRACTS/deployments/localhost.json

Next steps
  cd web && npm run dev          # старт фронта
  ./scripts/teardown.sh          # остановить всё
  ./scripts/resolve-demo.sh YES  # резолвнуть первый рынок

EOF
