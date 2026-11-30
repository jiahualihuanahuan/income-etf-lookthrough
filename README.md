# ETF Look-through

Pick any ETF from the **Cboe Canada screener list** and see what it really owns: fund → sub-funds →
… → individual securities. Weights multiply at every layer, the same security reached through several
paths is merged into one row, and whatever an issuer does not disclose is shown as
**Other / undisclosed**. A sub-fund we have no holdings for is shown as **Unresolved**. Neither is ever
estimated.

The main page has three lists, side by side on a wide screen and as tabs on a narrow one:

| List | Metric | Source |
|---|---|---|
| **AUM** | Cboe screener AUM (USD) | Cboe Canada screener export |
| **Diversification** | Effective number of holdings = 1 / HHI of the final look-through security weights (higher = more diversified). The weights are re-normalized over the disclosed individual securities. Cash, derivatives, Other/undisclosed and unresolved sub-funds are excluded from the HHI and shown next to it as the **gap**. | Holdings snapshot |
| **Sharpe** | Sharpe ratio since each fund's inception, on total returns with distributions reinvested, less the Canadian 3-month T-bill (time-varying) | Yahoo Finance adjusted close; Bank of Canada Valet `TB.CDN.90D.MID` |

Every ranking rule lives in `config/mappings.toml`. If a parameter is blank, that list shows a
"not chosen yet" state and no ranking. **Right now `return_frequency` is blank, so the Sharpe list is
pending.**

信息整理，不是买卖建议 / Information only, not investment advice.

## Run

```bash
docker compose up -d --build        # http://<server>:8093   (HOST_PORT=… to change)
```

Local without Docker (Python ≥ 3.11, standard library only):

```bash
python3 -m app.server               # PORT=8093 DATA_DIR=./data by default
python3 -m unittest discover -s tests -t .
```

## Data (`data/`, never committed)

| Path | What | How it gets there |
|---|---|---|
| `data/cboe-screener/*.csv` | Cboe Canada screener export; the newest file wins | copy the CSV in |
| `data/holdings.json` | normalized holdings for every fund we have data for | `scripts/build_snapshot.py` |
| `data/cboe-overview/fund_overview.csv` | optional; inception dates and names for funds that are not on the list | copy from the earlier Cboe crawl |
| `data/riskfree.json` | Bank of Canada 3-month T-bill yields, daily from 2001 | `scripts/fetch_riskfree.py` |
| `data/prices/<T>.json` | daily adjusted close for each listed ETF | `scripts/fetch_prices.py` |

Refresh everything with one command:

```bash
ISSUER_DIR=/workspace/cboe_etfs \
CURATED=/workspace/covered-call-holdings/2026-11-19/lookthru/holdings.json \
FUND_LIST_EXTRA=/workspace/cboe_etfs/etf_list.csv \
RELOAD_URL=http://localhost:8093/api/reload \
scripts/refresh.sh
```

`POST /api/reload` re-reads `data/`. After editing `config/mappings.toml`, restart the container.

### How the holdings snapshot is built

`scripts/build_snapshot.py` reads every `<issuer>/holdings.csv` from the earlier issuer crawl, plus
the optional curated covered-call `holdings.json`. It keeps one source per fund, chosen in this order:

1. a source that names its positions beats one that is mostly (≥ 50%) an "Other holdings" lump;
2. complete holdings beat top-N lists;
3. the fund's own file beats a copy found inside another fund's file;
4. the newer as-of date wins.

It then:

- converts weights to fractions of NAV;
- drops issuer summary lines such as "Total";
- drops rows that are an issuer's own look-through (Vanguard look-through rows and Hamilton
  "look-through:" rows), so nothing is counted twice;
- keeps the underlying fund block in iShares and Vanguard files as that underlying fund's own
  holdings, for example VUN's file gives VTI's holdings. It does this only when the parent holds that
  single fund at 95% or more.

Ticker keys follow these rules:

- **Canadian listings** become `RY.TO`.
- **US and other listings** stay bare, as in `AAPL`.
- **A stock whose ticker equals a fund ticker** gets `DLR.US` or `XXX.INTL`. This stops it from
  being opened as that fund.
- **Name-only rows** are matched with the `[names]` mapping, then an exact Cboe fund-name match,
  then a unique name→ticker index built from the data. Anything still unmatched stays `NAME:<name>`.

The importer prints every skipped issuer and every wrapper it trimmed.

## Editing rules: `config/mappings.toml`

This one file holds all of the following:

- data paths;
- the Cboe CSV column names;
- the three ranking definitions and Sharpe parameters;
- cash, derivative, other and fund name patterns;
- exchange suffixes;
- ticker aliases;
- name→ticker overrides;
- per-issuer import rules: weight units, complete issuers, rows to skip, and underlying-fund
  sections.

Add a `[names]` entry when the UI shows a sub-fund as unresolved that you know the ticker for.

## API

`GET /api/lists`, `GET /api/fund/<TICKER>` (any fund in the snapshot, not only listed ones),
`GET /api/status`, `POST /api/reload`, `GET /healthz`.

## Credits

The look-through algorithm is a Python port of `composeLookthrough` from portfolio-x-ray
(`src/lib/lookthru/lookthrough.ts`). Holdings come from the issuer crawl under `/workspace/cboe_etfs`
and the covered-call crawl.

## Limits

- Holdings are a snapshot. As-of dates differ by issuer and are shown per fund in **Sources**. The
  app does no live scraping.
- Funds with no holdings data stay **Unresolved**. Most of these are Purpose Yield Shares and
  Ninepoint single-stock funds.
- Yahoo Finance data is unofficial. The Bank of Canada T-bill series starts on 2001-01-02, so older
  funds' Sharpe windows start there, and the UI says so.
