#!/usr/bin/env bash
# Rebuild everything in DATA_DIR from local inputs + free public sources, then (optionally)
# tell a running server to reload.
#
#   ISSUER_DIR=/path/to/cboe_etfs CURATED=/path/to/holdings.json scripts/refresh.sh
#
# ISSUER_DIR  folder of <issuer>/holdings.csv (required for the holdings snapshot)
# CURATED     optional extra market-desk-lookthru/v1 holdings.json
# RELOAD_URL  optional, e.g. http://localhost:8093/api/reload
set -euo pipefail
cd "$(dirname "$0")/.."
DATA_DIR="${DATA_DIR:-$PWD/data}"; export DATA_DIR

lists=()
for f in "$DATA_DIR"/cboe-screener/*.csv; do [ -e "$f" ] && lists+=(--fund-list "$f"); done
[ -n "${FUND_LIST_EXTRA:-}" ] && lists+=(--fund-list "$FUND_LIST_EXTRA")

if [ -n "${ISSUER_DIR:-}" ]; then
  extra=(); [ -n "${CURATED:-}" ] && extra=(--curated "$CURATED")
  python3 scripts/build_snapshot.py --issuer-dir "$ISSUER_DIR" "${extra[@]}" "${lists[@]}"
fi
python3 scripts/fetch_riskfree.py
python3 scripts/fetch_prices.py
[ -n "${RELOAD_URL:-}" ] && curl -fsS -X POST "$RELOAD_URL" >/dev/null && echo "server reloaded"
