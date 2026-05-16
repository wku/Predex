#!/usr/bin/env bash
# Останавливает hardhat node, backend, docker compose

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="$ROOT/.local-state"

echo "[teardown] stopping market makers..."
if [ -f "$STATE_DIR/maker.pids" ]; then
  while read -r pid; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done < "$STATE_DIR/maker.pids"
  rm -f "$STATE_DIR/maker.pids"
fi
pkill -f "grid_maker.py" 2>/dev/null || true
pkill -f "inventory_maker.py" 2>/dev/null || true

echo "[teardown] stopping backend..."
if [ -f "$STATE_DIR/backend.pid" ]; then
  PID=$(cat "$STATE_DIR/backend.pid")
  kill "$PID" 2>/dev/null || true
  rm -f "$STATE_DIR/backend.pid"
fi
pkill -f "uvicorn app.main:app" 2>/dev/null || true

echo "[teardown] stopping hardhat node..."
if [ -f "$STATE_DIR/hardhat.pid" ]; then
  PID=$(cat "$STATE_DIR/hardhat.pid")
  kill "$PID" 2>/dev/null || true
  rm -f "$STATE_DIR/hardhat.pid"
fi
pkill -f "hardhat node" 2>/dev/null || true

echo "[teardown] stopping docker compose..."
cd "$ROOT/backend"
# Флаг --purge удаляет также Postgres + Redis volumes — гарантирует чистый старт
# следующего запуска. Без него orders/trades из прошлых сессий остаются в БД.
if [ "${1:-}" = "--purge" ]; then
  echo "[teardown]   --purge: удаляем volumes"
  docker compose down -v 2>/dev/null || docker-compose down -v 2>/dev/null || true
else
  docker compose down 2>/dev/null || docker-compose down 2>/dev/null || true
fi

# Также очищаем state-файлы и снимки если purge
if [ "${1:-}" = "--purge" ]; then
  rm -f "$STATE_DIR"/snapshot-*.json
  rm -f "$STATE_DIR"/trade-journal-*.jsonl
  rm -f "$STATE_DIR"/integration-actors.json
  rm -f "$STATE_DIR"/integration-report.{json,md}
  rm -f "$STATE_DIR"/trading-stats.json
  rm -f "$STATE_DIR"/withdrawal-summary.json
fi

echo "[teardown] done"
