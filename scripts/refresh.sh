#!/usr/bin/env bash
# Full data refresh (same as the weekly job). Thin wrapper around refresh/pipeline.py:
#
#   scripts/refresh.sh                    # everything: Cboe lists, issuer holdings, snapshot, prices, T-bill, reload
#   scripts/refresh.sh --skip-cboe        # reuse the current Cboe list files
#   scripts/refresh.sh --only ZWC,HMAX    # just these funds (+ their sub-funds)
#
# Env: DATA_DIR (default ./data), RELOAD_URL (default from [refresh] reload_url in config/mappings.toml).
# In Docker use:  docker compose run --rm refresh
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -m refresh.pipeline "$@"
