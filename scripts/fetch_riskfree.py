#!/usr/bin/env python3
"""Download the Bank of Canada 3-month T-bill yield series (free Valet API, no key) to DATA_DIR/riskfree.json.

Series id comes from [rankings.performance].risk_free_series in config/mappings.toml.
The Valet base URL is the same one listed under [fx].valet_base (or the documented default).
"""
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import data_path, load_config  # noqa: E402
from app.valet import DEFAULT_VALET_BASE, observations_url, parse_observations  # noqa: E402

UA = "income-etf-lookthrough"


def main() -> None:
    cfg = load_config()
    series = cfg["rankings"]["performance"]["risk_free_series"]
    base = (cfg.get("fx") or {}).get("valet_base") or DEFAULT_VALET_BASE
    url = observations_url(series, base, start_date="1990-01-01")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
            data = json.load(r)
    except Exception as e:  # noqa: BLE001
        sys.exit(f"{series}: fetch failed ({e.__class__.__name__}: {e}); keeping the previous file")
    obs = parse_observations(data, series)
    if len(obs) < 100:   # a broken response must not replace the last good file
        sys.exit(f"{series}: only {len(obs)} observations returned; keeping the previous file")
    out = data_path("riskfree_file")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"series": series, "source": url, "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "observations": [[d, v] for d, v in obs]}))
    tmp.replace(out)   # atomic swap
    print(f"{series}: {len(obs)} observations {obs[0][0]} .. {obs[-1][0]} -> {out}")


if __name__ == "__main__":
    main()
