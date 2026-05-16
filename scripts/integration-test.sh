#!/usr/bin/env bash
# Полный интеграционный тест: 4 рынка, 4 юзера, 1 маркетмейкер, резолв, redeem,
# withdrawal, проверка инвариантов, отчёт.
#
# Фазы:
#   0. teardown.sh && setup-local.sh (без шага 10 — маркетмейкеры запускаем сами)
#   1. Расширить seed до 4 рынков (уже сделано в seed-demo.mjs)
#   2. fund-actors: mint USDC + approvals для 4 users + MM + receiver
#   3. spawn 4 maker процессов (по одному на рынок)
#   4. snapshot-start
#   5. User1..4 параллельно делают по 1..3 ордера на каждом рынке
#   6. wait + snapshot-traded
#   7. resolve 4 рынков (YES, NO, YES, NO)
#   8. redeem-and-withdraw
#   9. snapshot-final
#  10. build-report

set -eo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

STATE_DIR="$PROJECT_ROOT/.local-state"
mkdir -p "$STATE_DIR"

log()  { echo "[integration] $*"; }
ok()   { echo "[done] $*"; }
fail() { echo "[FAIL] $*" >&2; exit 1; }

# ============================================================
# Фаза 0: чистый старт
# ============================================================
log "Phase 0/9: clean restart (purging volumes for fresh DB)"
if [ -f "scripts/teardown.sh" ]; then
  bash scripts/teardown.sh --purge >/dev/null 2>&1 || true
fi

# Запускаем setup но без шагов 9 (демо-юзер) и 10 (мейкеры) — поднимет вызывающий скрипт
SKIP_MAKERS=1 INTEGRATION_MODE=1 bash scripts/setup-local.sh
ok "stack up, makers not started yet"

# Загружаем deploy данные для shell
CTF=$(jq -r '.contracts.ConditionalTokens' contracts/deployments/localhost.json)
EXCHANGE=$(jq -r '.contracts.CTFExchange' contracts/deployments/localhost.json)
USDC=$(jq -r '.contracts.USDC' contracts/deployments/localhost.json)
RPC_URL="http://localhost:8545"
API_URL="http://localhost:8000"

# ============================================================
# Фаза 1: подготовка акторов (mint + approvals)
# ============================================================
log "Phase 1/9: fund actors"
cd contracts
npx hardhat run --network localhost scripts/integration/fund-actors.ts 2>&1 | tail -20
cd ..
ok "actors funded"

# ============================================================
# Фаза 2: spawn маркет мейкеров (один процесс на рынок)
# ============================================================
log "Phase 2/9: spawn market makers"

# MarketMaker private key из integration-actors.json (signer[4])
# MM привязаны к рынкам: MarketMaker{i+1} ↔ market[i]. Берём из integration-actors.json.
> "$STATE_DIR/maker.pids"
N_MARKETS=$(jq 'length' "$STATE_DIR/demo-markets.json")
for i in $(seq 0 $((N_MARKETS - 1))); do
  MID=$(jq -r ".[$i].market_id" "$STATE_DIR/demo-markets.json")
  MID_SHORT=$(echo "$MID" | cut -c1-24)
  MM_ROLE="MarketMaker$((i + 1))"
  MM_PK=$(jq -r ".[] | select(.role == \"$MM_ROLE\") | .privateKey" "$STATE_DIR/integration-actors.json")
  MM_ADDR=$(jq -r ".[] | select(.role == \"$MM_ROLE\") | .address" "$STATE_DIR/integration-actors.json")

  (
    cd examples/market-maker
    API_BASE_URL="$API_URL" \
    WEB3_RPC_URL="$RPC_URL" \
    CHAIN_ID=31337 \
    EXCHANGE_ADDRESS="$EXCHANGE" \
    CTF_ADDRESS="$CTF" \
    USDC_ADDRESS="$USDC" \
    MAKER_PRIVATE_KEY="$MM_PK" \
    MARKET_ID="$MID" \
    NUM_LEVELS=4 \
    REFRESH_INTERVAL_SEC=15 \
    SPREAD_BPS=250 \
    LEVEL_STEP_BPS=75 \
    ORDER_EXPIRATION_SEC=3600 \
    uv run python grid_maker.py > "$STATE_DIR/maker-$i.log" 2>&1 &
    echo $! >> "$STATE_DIR/maker.pids"
  )
  log "  $MM_ROLE ($MM_ADDR) → market=$MID_SHORT..."
done

# Ждём пока стаканы наполнятся реальной ликвидностью на ОБЕИХ сторонах.
# Фиксированный sleep ненадёжен потому что MM между циклами отменяет
# ордера, и юзер может стартовать в окне пустого стакана.
log "  waiting for orderbooks to fill (up to 60s)..."
FILLED_OK=0
for i in $(seq 1 60); do
  ALL_OK=1
  for j in $(seq 0 $((N_MARKETS - 1))); do
    MID=$(jq -r ".[$j].market_id" "$STATE_DIR/demo-markets.json")
    BIDS_0=$(curl -s "$API_URL/api/orderbook/$MID/0" | jq '.bids | length' 2>/dev/null || echo 0)
    ASKS_0=$(curl -s "$API_URL/api/orderbook/$MID/0" | jq '.asks | length' 2>/dev/null || echo 0)
    BIDS_1=$(curl -s "$API_URL/api/orderbook/$MID/1" | jq '.bids | length' 2>/dev/null || echo 0)
    ASKS_1=$(curl -s "$API_URL/api/orderbook/$MID/1" | jq '.asks | length' 2>/dev/null || echo 0)
    if [ "$BIDS_0" -lt 2 ] || [ "$ASKS_0" -lt 2 ] || [ "$BIDS_1" -lt 2 ] || [ "$ASKS_1" -lt 2 ]; then
      ALL_OK=0
      break
    fi
  done
  if [ "$ALL_OK" = "1" ]; then
    log "  all 4 orderbooks have >=2 bids and >=2 asks on both outcomes (after ${i}s)"
    FILLED_OK=1
    break
  fi
  sleep 1
done
if [ "$FILLED_OK" = "0" ]; then
  log "  WARN: orderbooks not fully populated after 60s, proceeding anyway"
fi
ok "makers running"

# ============================================================
# Фаза 3: snapshot-start
# ============================================================
log "Phase 3/9: snapshot-start"
cd contracts
SNAPSHOT_LABEL=start npx hardhat run --network localhost scripts/integration/snapshot-balances.ts 2>&1 | tail -3
cd ..

# ============================================================
# Фаза 4: пользовательская торговля (User1..4 параллельно)
# ============================================================
log "Phase 4/9: user trading (4 users, 1-3 random trades per market)"

declare -a USER_PIDS=()
for ROLE in User1 User2 User3 User4; do
  USER_PK=$(jq -r ".[] | select(.role == \"$ROLE\") | .privateKey" "$STATE_DIR/integration-actors.json")
  (
    cd examples/market-maker
    USER_ROLE="$ROLE" \
    USER_PK="$USER_PK" \
    API_BASE_URL="$API_URL" \
    WEB3_RPC_URL="$RPC_URL" \
    CHAIN_ID=31337 \
    EXCHANGE_ADDRESS="$EXCHANGE" \
    CTF_ADDRESS="$CTF" \
    USDC_ADDRESS="$USDC" \
    RANDOM_SEED=42 \
    uv run python user_trade.py
  ) &
  USER_PIDS+=($!)
done

for pid in "${USER_PIDS[@]}"; do
  wait "$pid" || log "  (user pid $pid exited non-zero, see journals)"
done
ok "user trading complete"

# Дождаться matching engine
log "  waiting for matching + settlement (max 120s, polling settled count)..."
# Settlement worker имеет MAX_RETRIES попыток с exponential backoff и
# wait_for_receipt timeout=180 сек. Даём 120 секунд (на 10-20 trade'ов
# при mining'е каждой tx ~ 1 сек это с запасом).
for i in $(seq 1 120); do
  TOTAL=$(docker compose -f backend/docker-compose.yml exec -T postgres psql -U ctf -d ctf_clob -tAc "SELECT COUNT(*) FROM trades" 2>/dev/null | tr -d ' ')
  SETTLED=$(docker compose -f backend/docker-compose.yml exec -T postgres psql -U ctf -d ctf_clob -tAc "SELECT COUNT(*) FROM trades WHERE settled = true" 2>/dev/null | tr -d ' ')
  if [ -n "$TOTAL" ] && [ -n "$SETTLED" ] && [ "$TOTAL" -gt 0 ] && [ "$TOTAL" = "$SETTLED" ]; then
    log "  all $TOTAL trades settled after ${i}s"
    break
  fi
  if [ $((i % 10)) -eq 0 ]; then
    log "  ...${i}s: ${SETTLED:-?}/${TOTAL:-?} trades settled"
  fi
  sleep 1
done

# Дамп settlement-связанных строк бэкенда для диагностики
log "  settlement-related backend log lines (last 20):"
grep -iE "settlement|settle|fillorder|tx_hash" "$STATE_DIR/backend.log" 2>/dev/null | tail -20 | sed 's/^/    /' || true

# ============================================================
# Фаза 5: snapshot-traded
# ============================================================
log "Phase 5/9: snapshot-traded"
cd contracts
SNAPSHOT_LABEL=traded npx hardhat run --network localhost scripts/integration/snapshot-balances.ts 2>&1 | tail -3
cd ..

# ============================================================
# Фаза 6: resolve all markets (alternating YES/NO)
# ============================================================
log "Phase 6/9: resolve 4 markets (YES, NO, YES, NO)"
for i in $(seq 0 $((N_MARKETS - 1))); do
  MID=$(jq -r ".[$i].market_id" "$STATE_DIR/demo-markets.json")
  if [ $((i % 2)) -eq 0 ]; then
    OUTCOME="YES"
    OUTCOME_IDX=0
  else
    OUTCOME="NO"
    OUTCOME_IDX=1
  fi
  RESP=$(curl -s -X POST "$API_URL/api/admin/resolve" \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer local-admin-token" \
    -d "{\"market_id\": \"$MID\", \"outcome\": $OUTCOME_IDX}")
  if echo "$RESP" | grep -q "Internal Server Error"; then
    fail "resolve failed for $MID: $RESP"
  fi
  log "  $MID → $OUTCOME"
done
ok "all markets resolved"

# Дождаться event_listener чтобы обновить markets в БД
log "  waiting 10s for event listener..."
sleep 10

# Обновляем demo-markets.json свежими данными (resolved/outcome) для отчёта
log "  refreshing markets metadata..."
TMP=$(mktemp)
echo "[" > "$TMP"
for i in $(seq 0 $((N_MARKETS - 1))); do
  MID=$(jq -r ".[$i].market_id" "$STATE_DIR/demo-markets.json")
  curl -s "$API_URL/api/markets/$MID" >> "$TMP"
  if [ $i -lt $((N_MARKETS - 1)) ]; then echo "," >> "$TMP"; fi
done
echo "]" >> "$TMP"
mv "$TMP" "$STATE_DIR/demo-markets.json"

# ============================================================
# Фаза 7: stop makers + redeem + withdraw
# ============================================================
log "Phase 7/9: stop makers + redeem + withdraw"

# Остановим maker-процессы чтобы не было лишних ордеров
if [ -f "$STATE_DIR/maker.pids" ]; then
  while read -r p; do
    kill "$p" 2>/dev/null || true
  done < "$STATE_DIR/maker.pids"
  pkill -f "grid_maker.py" 2>/dev/null || true
fi
sleep 2

cd contracts
npx hardhat run --network localhost scripts/integration/redeem-and-withdraw.ts
cd ..
ok "redeem + withdraw complete"

# ============================================================
# Фаза 8: snapshot-final
# ============================================================
log "Phase 8/9: snapshot-final"
cd contracts
SNAPSHOT_LABEL=final npx hardhat run --network localhost scripts/integration/snapshot-balances.ts 2>&1 | tail -3
cd ..

# ============================================================
# Фаза 9: build report
# ============================================================
log "Phase 9/9: collect trading stats + build report"
cd examples/market-maker
# Нужен asyncpg — он установлен в venv маркет-мейкера (зависимость web3)
uv run python ../../scripts/integration/mm-stats.py
uv run python ../../scripts/integration/build-report.py
EXIT=$?
cd ..

exit $EXIT
