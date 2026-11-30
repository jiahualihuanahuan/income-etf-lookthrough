#!/usr/bin/env python3
"""Download the Bank of Canada 3-month T-bill yield series (free Valet API, no key) to DATA_DIR/riskfree.json.

Series id comes from [rankings.performance].risk_free_series in config/mappings.toml.
"""
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import data_path, load_config  # noqa: E402


def main() -> None:
    series = load_config()["rankings"]["performance"]["risk_free_series"]
    url = f"https://www.bankofcanada.ca/valet/observations/{series}/json?start_date=1990-01-01"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "income-etf-lookthrough"}), timeout=60) as r:
        data = json.load(r)
    obs = []
    for o in data["observations"]:
        v = (o.get(series) or {}).get("v")
        if v not in (None, ""):
            obs.append([o["d"], float(v)])
    out = data_path("riskfree_file")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"series": series, "source": url, "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "observations": obs}))
    print(f"{series}: {len(obs)} observations {obs[0][0]} .. {obs[-1][0]} -> {out}")


if __name__ == "__main__":
    main()
