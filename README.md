# income-etf-lookthrough

Pick any ETF from the **Cboe Canada screener list** and see what it really owns: fund → sub-funds →
… → individual securities. Weights multiply at every layer, the same security reached through several
paths is merged into one row, and whatever an issuer does not disclose is shown as
**Other / undisclosed**. A sub-fund we have no holdings for is shown as **Unresolved**. Neither is ever
estimated.

The main page has three lists, side by side on a wide screen and as tabs on a narrow one:

| List | Metric | Source |
|---|---|---|
| **AUM** | AUM in USD. Screener figures are already in USD. A CAD-only AUM (from the Cboe fund overview, typically an extra fund) is converted at the Bank of Canada `FXUSDCAD` rate on the AUM as-of date, or the nearest earlier observation; converted rows are marked **FX**. If a published USD AUM and a CAD AUM are both present, the published USD figure is used for ranking and the CAD figure is kept on the row (no conversion on top of a figure Cboe already published in USD). A thin overview row that has only `aum_usd` (no CAD AUM or as-of) is used as-is. Mixed-currency share classes are summed after conversion. If the rate cannot be fetched, the fund stays unranked. | Cboe Canada screener export; overview AUM + Bank of Canada Valet `FXUSDCAD` |
| **Diversification** | Effective number of **stocks** = 1 / HHI of the final look-through stock weights (higher = more diversified), re-normalized over the disclosed stocks. Excluded from the HHI and shown next to it: the **gap** (Other/undisclosed + unresolved sub-funds) and **non-stock** (bonds, preferreds, commodities and other non-equity securities, plus *unclassified* securities whose asset class is unknown; those are never assumed to be stocks). Funds that hold no stocks are listed as "Not ranked" with the reason. | Holdings snapshot; the stock/non-stock rules are in `[asset_class]` |
| **Sharpe** | Sharpe ratio since the **Cboe inception date**, on **daily** total returns with distributions reinvested, less the Canadian 3-month T-bill (time-varying, compound per-day rate). Yahoo prices before inception are discarded, so years are measured from that date. If no Cboe inception is published, the window starts at the first Yahoo price (never guessed). Each row shows inception and years of history; funds under 3 years are badged "short". | Yahoo Finance adjusted close; Cboe inception; Bank of Canada Valet `TB.CDN.90D.MID` |

**Favourites.** Every ETF row, and every fund page, has a ☆ star. Starred ETFs show in a
**Favourites** section above the three lists, with AUM, effective N (stocks), gap, Sharpe and
history length for each. There is **one shared list**, saved on the server in
`data/favourites.json`, and everyone who can open the app sees and edits the same list. No sign-in
is involved. In the browser, all storage goes through one small `FavStore` object (`load`, `star`,
`unstar`) in `web/app.js`. On the server it is `app/favourites.py`, which writes atomically under a
lock, so two people starring at the same moment both win.

Share classes of the same fund (`.T` target cash-flow units, `.B` / `.F` hedged or unhedged,
`.U` USD, …) are grouped: each of the three lists, and the search picker, show **one expandable
row per fund**, with the other classes nested under it. The grouping rules live in
`[share_classes]` in `config/mappings.toml` (suffix list, explicit class→fund overrides, and
which ticker / which numbers the parent row shows). Current choices (Jenny, 2026-11-30): the
parent row **sums AUM** across listed classes and shows the **main class's** Sharpe and
diversification (effective N); the main ticker is the unsuffixed base when it is listed,
otherwise the class with the **largest AUM**. Hedged/unhedged twins that do not share a
ticker root (e.g. `ZPH` under `ZPW`, `ZWS` under `ZWH`) are listed in
`[share_classes.overrides]`. `USCC.U` is standalone (no Canadian `USCC`). Favourites stay
per ticker. `[refresh] share_class_fallback` (kept `true`) is separate: it only copies
holdings onto a class whose own fetch failed.

Every ranking rule lives in `config/mappings.toml`. If a parameter is blank, that list shows a
"not chosen yet" state and no ranking. Current choices: daily returns, compound T-bill conversion
((1 + yield)^(1/252) − 1), and stocks only for diversification.

信息整理，不是买卖建议 / Information only, not investment advice.

## Run on a server (Docker)

The repo holds code and config only. `data/` is built on the server by the refresh job and is
never committed. First deployment:

```bash
git clone https://github.com/jiahualihuanahuan/income-etf-lookthrough.git
cd income-etf-lookthrough
docker compose build                    # one image for the app, the scheduler and the refresh job
docker compose run --rm refresh         # FIRST BUILD of ./data — about 25–30 minutes, see "Refresh" below
docker compose up -d                    # app on http://<server>:8093 + weekly refresh-scheduler
```

Updating an existing deployment:

```bash
cd income-etf-lookthrough
git pull
docker compose up -d --build            # rebuilds the image, restarts app + scheduler; ./data is kept
```

Until `./data` has been built, the app does not crash. It shows a **"Data not built yet — run the
refresh"** page that names what is missing and the command above. If you start with
`docker compose up -d` instead, the scheduler notices the empty `./data` and runs the first build
by itself (`[refresh] run_on_start_if_empty`); the page says "a refresh is running" and reloads
itself until the data is there. Only one refresh can run at a time (lock file
`data/refresh/.lock`), so starting both is harmless.

Compose services:

| Service | What | Notes |
|---|---|---|
| `income-etf-lookthrough` | the web app (port `${HOST_PORT:-8093}`) | standard-library Python |
| `refresh-scheduler` | sleeps until the weekly slot, runs the refresh, POSTs `/api/reload` | `python -m refresh.scheduler`; `docker compose logs -f refresh-scheduler` |
| `refresh` | one-off manual refresh / first build | profile `manual`, so `up` never starts it; use `docker compose run --rm refresh` |

All three share `./data:/data` and `./config:/app/config:ro`.

Local without Docker (Python ≥ 3.11):

```bash
python3 -m app.server               # PORT=8093 DATA_DIR=./data by default (web app: standard library only)
pip install -r requirements-refresh.txt && python -m playwright install chromium
python3 -m refresh.pipeline         # build ./data
python3 -m unittest discover -s tests -t .
```

## Refresh (weekly job)

**Schedule:** weekly, **Sunday 03:00 America/Toronto** by default. Change it in
`config/mappings.toml`:

```toml
[refresh]
schedule = "sun 03:00"            # mon … sun, HH:MM 24-hour
timezone = "America/Toronto"
```

or with env `REFRESH_SCHEDULE="wed 22:30"` / `REFRESH_TZ=...` on the compose services. The
scheduler re-reads the file before each wait, so a new time applies after the current wait; restart
it (`docker compose restart refresh-scheduler`) to apply immediately. `data/refresh/scheduler.json`
shows the active schedule and the next run; `python -m refresh.scheduler --print` prints it.

**What one run does** (`refresh/pipeline.py`, also `scripts/refresh.sh`), in order:

1. **Cboe Canada lists** (`refresh/cboe.py`). Opens the public screener page in headless Chromium
   once (the site's API sits behind an AWS WAF that only answers a browser) and calls its own
   `search-api/search_v2` endpoint, then the per-fund `data-api`:
   - the options-strategies list the app ranks (`c=CAD&fi_s=11&ju=39&pt=ETF,PTF`) →
     `data/cboe-screener/cboe-canada-etf-screener-options-strategies-<date>.csv` (newest 4 kept);
   - every Canadian-listed ETF share class (`ju=39&pt=ETF,PTF`, including USD classes such as
     BEPR.U) plus `data-api/funds/{ticker}.json` and `data-api/funds/{ticker}/daily.json` for
     native AUM, trading currency and the AUM as-of date → `data/cboe-overview/fund_overview.csv`.
     Search `CAD:aum` (requested as `CAD$3axaum`) and `usd_aum` are used only when the daily
     snapshot is missing, so a thin older file remains valid and a successful refresh keeps the
     richer columns (`aum`, `trading_currency`, `nav_aum_as_of`, inception, every share class).
     Tickers already in the previous overview are not dropped if one pull misses them. If too
     few per-fund details arrive, the previous overview is kept.
   A failed or suspiciously short list pull (< `min_list_size`) keeps the previous files.
   To refresh only this step (no issuer crawl): `docker compose run --rm refresh python -m refresh.pipeline --cboe-only`
   (or `python -m refresh.cboe`).
2. **Issuer holdings** (`refresh/adapters.py`), fund by fund, from each issuer's own public site.
   The Cboe "provider" picks the adapter (`[refresh.issuer_adapters]`). Sub-funds found in a fund's
   holdings (a Canadian ETF in the Cboe universe, e.g. HHIS → LLHE, ZWB → ZEB, XSP → IVV block) are
   fetched too, up to `max_subfund_depth = 3`. A **successful** fetch replaces
   `data/holdings-cache/<TICKER>.json`; a **failed or blocked** fetch is logged and leaves that file
   — the last good data — exactly as it was. Nothing is estimated: a fund that never succeeded has
   no holdings and shows as unresolved.
3. **Snapshot**: the cache is exported to `data/issuers/<adapter>/holdings.csv` and
   `scripts/build_snapshot.py` rebuilds `data/holdings.json` (written to a temp file and swapped in
   only if the build succeeds).
4. **Bank of Canada** 3-month T-bill (`scripts/fetch_riskfree.py`), USD/CAD FX
   (`scripts/fetch_fx.py`, series `FXUSDCAD`) and **Yahoo** adjusted-close
   prices (`scripts/fetch_prices.py`). Each writes atomically; a failure keeps the old file.
5. **`POST /api/reload`** to the app (`[refresh] reload_url`, default
   `http://income-etf-lookthrough:8093/api/reload` on the compose network; env `RELOAD_URL`).
   If the app is not running (first build), the data is simply read at its next start.

**Politeness.** One User-Agent, at least 1.1 s between requests to the same host, robots.txt
`Crawl-delay` honoured (Global X 30 s, Brompton 10 s — Global X alone is ~25 of the run's minutes),
retries with back-off on 429/503. Bot walls (Cloudflare, Vercel, 401/403) are **never** worked
around: the fund is logged as `blocked`. Issuer responses are cached on disk in `data/cache/http/`
for `cache_ttl_hours = 20`, so re-running the same day re-uses them.

**Results of every run:** `data/refresh/last_run.json` (status, timings, per-fund and per-adapter
ok/failed/blocked/kept-previous counts) and a log in `data/refresh/logs/` (newest 20 kept).
`/api/status` → `data` shows the last run and the next scheduled one.

Useful variants:

```bash
docker compose run --rm refresh python -m refresh.pipeline --skip-cboe          # keep the current Cboe list
docker compose run --rm refresh python -m refresh.pipeline --cboe-only          # list + overview only; no issuer crawl
docker compose run --rm refresh python -m refresh.pipeline --only ZWC,HMAX      # a few funds (+ sub-funds)
docker compose run --rm refresh python -m refresh.pipeline --adapters bmo,ci    # one or two issuers
```

### Issuer adapters

| Adapter | Cboe provider(s) | Source | Scope |
|---|---|---|---|
| `bmo` | BMO | public GraphQL fund API (`df.bmogam.com`) | full, daily |
| `hamilton` | Hamilton ETFs | fund page table | full, month-end |
| `harvest` | Harvest Portfolios Group | holdings `.xlsx` | full, month-end |
| `evolve` | Evolve ETFs | daily holdings CSV | full |
| `globalx` | Global X | fund page | top 10 (site publishes no more) |
| `ci` | CI, Invesco | daily holdings CSV export (fund ids read from CI's ETF price page) | full |
| `brompton` | Brompton Group | fund page (slug from the product sitemap) | top 25, quarterly |
| `ninepoint` | Ninepoint Partners | fund page "Underlying Equity Exposure" | as published |
| `purpose` | Purpose Investments | fund JSON API | full — **currently blocked** by a Vercel bot check, so logged as `blocked` |
| `ishares` | iShares | holdings CSV (pages from BlackRock's product list) | full, incl. the underlying fund's block (e.g. XSP → IVV) |
| `cibc` | CIBC | daily holdings `.xlsx` (all ETFs) | full |
| `rbc` | RBC GAM | public CMS JSON | full, names only |
| `nbi` | National Bank Investments | fund page | top 10 |
| `guardian` | Guardian Capital | fund page | top holdings |
| `mulvihill` | Mulvihill | monthly fact-sheet PDF (`pdftotext`) | top holdings |
| `firsttrust` | First Trust | holdings listing page | full |
| — | Vanguard, J.P. Morgan, Manulife, Mackenzie, Dynamic, Fidelity, AGF, LongPoint, Corton | reasons in `[refresh.unsupported]` (robots.txt, 403/Cloudflare, no weights published, JS-only) | logged every run |

Page ids that cannot be derived from the ticker live in `[refresh.source_keys.*]` (Brompton,
Ninepoint, Purpose slugs; CI fund ids are discovered automatically). Add an entry there when the
log says "add it under [refresh.source_keys…]".

## Data (`data/`, never committed)

| Path | What | Written by |
|---|---|---|
| `data/cboe-screener/*.csv` | Cboe options-strategies list; the newest file wins | refresh step 1 |
| `data/cboe-overview/fund_overview.csv` | every Canadian-listed ETF share class: name, issuer, asset classes, inception, currencies, native AUM, AUM as-of | refresh step 1 |
| `data/holdings-cache/<T>.json` | last good holdings per fund, as published | refresh step 2 |
| `data/issuers/<adapter>/holdings.csv` | the cache in the importer's input format | refresh step 3 |
| `data/holdings.json` | normalized holdings snapshot the app reads | `scripts/build_snapshot.py` |
| `data/riskfree.json` | Bank of Canada 3-month T-bill yields, daily from 2001 | `scripts/fetch_riskfree.py` |
| `data/fx-usdcad.json` | Bank of Canada USD/CAD (`FXUSDCAD`, CAD per 1 USD), daily | `scripts/fetch_fx.py` |
| `data/prices/<T>.json` | daily adjusted close for each listed ETF | `scripts/fetch_prices.py` |
| `data/refresh/` | `last_run.json`, `scheduler.json`, `logs/`, `.lock` | refresh job |
| `data/cache/http/` | issuer response cache (pruned after 30 days) | refresh job |
| `data/favourites.json` | the shared favourites list | the ☆ buttons in the app |

`POST /api/reload` re-reads `data/`. After editing `config/mappings.toml` (other than the
schedule), restart the app: `docker compose restart income-etf-lookthrough`.

### How the holdings snapshot is built

`scripts/build_snapshot.py` reads every `<issuer>/holdings.csv` under `--issuer-dir` (the refresh
job passes `data/issuers`; any folder in the same format works, plus an optional curated
`--curated holdings.json`). It keeps one source per fund, chosen in this order:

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
- share-class grouping for the main lists and the ETF picker (`[share_classes]`);
- cash, derivative, other and fund name patterns;
- exchange suffixes;
- ticker aliases;
- name→ticker overrides;
- per-issuer import rules: weight units, complete issuers, rows to skip, and underlying-fund
  sections;
- the refresh job: schedule, politeness, Cboe filters, issuer → adapter map, page ids, and the
  reasons for issuers that cannot be scraped (`[refresh]`).

Add a `[names]` entry when the UI shows a sub-fund as unresolved that you know the ticker for.

## API

- `GET /api/lists`
- `GET /api/fund/<TICKER>`: any fund in the snapshot, not only listed ones
- `GET /api/status`
- `POST /api/reload`
- `GET /healthz`
- `GET /api/favourites`
- `PUT /api/favourites` with `{"tickers": [...]}`
- `POST /api/favourites/<T>` (star) and `DELETE /api/favourites/<T>` (unstar)

## Credits

The look-through algorithm is a Python port of `composeLookthrough` from portfolio-x-ray
(`src/lib/lookthru/lookthrough.ts`). The issuer adapters are ports of the earlier Cboe/issuer and
covered-call crawlers.

## Limits

- Holdings are a weekly snapshot. As-of dates differ by issuer (daily for BMO/CI/Evolve/iShares,
  month-end for Hamilton/Harvest, quarterly for Brompton) and are shown per fund in **Sources**.
  The web app itself does no scraping; only the refresh job does.
- Funds with no holdings data stay **Unresolved**. Most of these are Purpose funds (site blocks
  scripts), Ninepoint single-stock funds (no weights published), and the issuers listed in
  `[refresh.unsupported]`.
- The Cboe step needs headless Chromium; if Cboe changes its site, the previous list files stay in
  use and the log says why.
- Yahoo Finance data is unofficial. The Sharpe window starts at the Cboe inception date; Yahoo
  prices before that date are discarded. If no Cboe inception is published, the first Yahoo price
  is used instead. The Bank of Canada T-bill series starts on 2001-01-02, so a still-older window
  is cut to that date, and the UI says so.
- CAD-only AUM is converted at the Bank of Canada `FXUSDCAD` rate (CAD per 1 USD) on the AUM
  as-of date or the nearest earlier observation. The rate is never hardcoded. If a published
  USD AUM and a CAD AUM are both present, the published USD figure is used for ranking (the
  CAD figure stays on the row; it is not converted on top of the published USD). A thin
  overview row with only `aum_usd` is used as-is. If the series has not been fetched or no
  observation exists on or before that date, the fund stays unranked.
