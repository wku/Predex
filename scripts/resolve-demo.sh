#!/usr/bin/env bash
# Резолвит первый демо-рынок.
# Usage: ./resolve-demo.sh YES  или  ./resolve-demo.sh NO  или  ./resolve-demo.sh <market_id> <YES|NO>

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="$ROOT/.local-state"
API="${API_BASE_URL:-http://localhost:8000}"
TOKEN="${ADMIN_API_TOKEN:-local-admin-token}"

if [ $# -eq 1 ]; then
  # Один арг — outcome, market берём первый из demo
  MARKET_ID=$(node -e "console.log(require('$STATE_DIR/demo-markets.json')[0].market_id)")
  OUTCOME_STR="$1"
elif [ $# -eq 2 ]; then
  MARKET_ID="$1"
  OUTCOME_STR="$2"
else
  echo "Usage: $0 [<market_id>] <YES|NO>"
  exit 1
fi

if [ "$OUTCOME_STR" = "YES" ]; then
  OUTCOME=0
elif [ "$OUTCOME_STR" = "NO" ]; then
  OUTCOME=1
else
  echo "Outcome must be YES or NO"
  exit 1
fi

echo "Resolving $MARKET_ID as $OUTCOME_STR (outcome=$OUTCOME)..."

curl -s -X POST "$API/api/admin/resolve" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"market_id\":\"$MARKET_ID\",\"outcome\":$OUTCOME}"

echo
echo "Done. Winners can now redeem via web/portfolio."
