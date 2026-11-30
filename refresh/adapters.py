"""One adapter per issuer website: fetch ONE fund's published holdings.

Ported from the box-side crawlers (covered-call-holdings/scrape.py, cboe_etfs/ishares.py,
ciscrape.py, ftbuild.py). Every adapter takes a Fund and returns a Result, or raises
http.Blocked / http.NoData. Nothing is estimated: a fund whose page has no weights fails.

Row fields (all strings except weight_pct):
  holding_ticker  as the issuer writes it ("RY CN EQUITY", "AAPL", "XIU") or ""
  holding_name    as published
  weight_pct      percent of NAV (5.0 = 5 %), negative values kept
  asset_class     the issuer's own asset-class column when it has one; otherwise only
                  "options" / "forwards" / "cash" when the row is obviously one of those
  sector, country, coupon, maturity
  section         0 = the fund's own holdings; 1 = an underlying fund's holdings appended to
                  the same file (iShares) — build_snapshot.py decides what to do with it
"""
from __future__ import annotations

import csv
import datetime as dt
import html as htmlmod
import io
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path

from app.config import load_config

from .http import Blocked, NoData, get

HERE = Path(__file__).resolve().parent


@dataclass
class Fund:
    ticker: str
    name: str = ""
    issuer: str = ""       # Cboe provider name
    adapter: str = ""
    source_key: str = ""   # issuer-specific id/slug when the URL cannot be built from the ticker


@dataclass
class Result:
    rows: list[dict]
    as_of: str
    source_url: str
    scope: str                     # contains "full" or "top ..." (build_snapshot.py reads this)
    method: str = ""
    meta: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------ helpers
def strip(s) -> str:
    return re.sub(r"\s+", " ", htmlmod.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(s) -> str:
    if s is None:
        return ""
    if isinstance(s, (dt.date, dt.datetime)):
        return s.strftime("%Y-%m-%d")
    s = str(s)
    m = re.search(r"(20\d\d)[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(20\d\d)", s)
    if m and m[1][:3].lower() in MONTHS:
        return f"{m[3]}-{MONTHS[m[1][:3].lower()]:02d}-{int(m[2]):02d}"
    m = re.search(r"(\d{1,2})/(\d{1,2})/(20\d\d)", s)  # mm/dd/yyyy
    if m:
        return f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}"
    return ""


def num(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return None if x != x else float(x)
    s = str(x).strip().replace(",", "").replace("$", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()%").strip()
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


OPT_RE = re.compile(r"\b(call|put)@|\b(call|put)\s+[A-Z]{3}\s+\d|\b(call|put)\s*option|written option|options? written|"
                    r"\boptions?\b.*\b(call|put)\b|\d{2}/\d{2}/\d{2,4}\s+[CP]\s?\d|\s[CP]\d+(\.\d+)?\s*(EQUITY)?$", re.I)
CASH_RE = re.compile(r"\b(cash|t-?bills?|treasury bills?|money market|other assets|assets (and|less) liabilities|"
                     r"net other|receivable|payable|margin)\b", re.I)
FWD_RE = re.compile(r"\b(forward|fx contract|currency contract|swap|future)", re.I)
FUND_RE = re.compile(r"\b(ETF|ETFs|fund|trust units|yield maximizer|daymax|high income shares|covered call)\b", re.I)


def kind_hint(name: str, ticker: str = "", hint: str = "") -> str:
    """'options' / 'forwards' / 'cash' for obvious non-security rows, else ''."""
    n, t, h = name or "", ticker or "", (hint or "").lower()
    if OPT_RE.search(n) or OPT_RE.search(t) or "option" in h:
        return "options"
    if FWD_RE.search(n) or "forward" in h or "derivative" in h:
        return "forwards"
    if "cash" in h or (CASH_RE.search(n) and not FUND_RE.search(n)):
        return "cash"
    return ""


def row(ticker="", name="", weight=None, asset_class="", sector="", country="", coupon="", maturity="", section=0) -> dict:
    return {"holding_ticker": (ticker or "").strip(), "holding_name": (name or "").strip(),
            "weight_pct": None if weight is None else round(float(weight), 6),
            "asset_class": asset_class or kind_hint(name, ticker), "sector": sector or "", "country": country or "",
            "coupon": "" if coupon in (None, "") else str(coupon), "maturity": maturity or "", "section": section}


def table_rows(tb: str, cell: str = "t[dh]") -> list[list[str]]:
    out = []
    for tr in re.findall(r"<tr\b.*?</tr>", tb, re.S):
        out.append([strip(x) for x in re.findall(rf"<{cell}[^>]*>(.*?)</{cell}>", tr, re.S)])
    return out


def xlsx_sheets(content: bytes) -> dict[str, list[list]]:
    """All sheets of an .xlsx as lists of row values (openpyxl, read-only)."""
    import openpyxl  # imported lazily so the web app never needs it
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}


# ------------------------------------------------------------------------------ adapters
HAMILTON_FUNDS = set("AMAX BDAY CDAY CMAX EMAX FMAX HDIV HMAX HYLD IMAX LMAX QDAY QMAX RMAX SDAY SMAX UMAX HFIN HCAL HFG "
                     "HUTS HFN SMVP QMVP UMVP CMVP HBIL HBND HCA HEB HBA HUM CWIN SWIN WHYP MIX CGOV UGOV".split())


def a_hamilton(f: Fund) -> Result:
    url = f"https://hamiltonetfs.com/etf/{f.ticker.lower().replace('.', '-')}/"
    t = get(url).text
    i = t.find('id="etf-holdings')
    i = i if i >= 0 else t.find("Holdings</")
    if i < 0:
        raise NoData("no holdings table on page")
    as_of = parse_date((re.findall(r"As at ([A-Za-z]+ \d{1,2}, 20\d\d)", strip(t[max(0, i - 800):i])) or [""])[-1])
    rows = []
    for c in table_rows(t[i:t.find("</table>", i)])[1:]:
        if len(c) < 3 or num(c[2]) is None:
            continue
        tk = c[0]
        is_fund = (re.search(r"(MAX|DAY|MVP|HYLD|HDIV|HFIN|HCAL)$", tk) and FUND_RE.search(c[1])) or tk in HAMILTON_FUNDS
        rows.append(row(tk, c[1], num(c[2]), asset_class="" if not is_fund else "",
                        country="CA" if is_fund else ""))
    return Result(rows, as_of, url, "full (issuer fund page, month-end)", "issuer fund page HTML table")


def a_harvest(f: Fund) -> Result:
    url = f"https://harvestportfolios.com/wp-content/uploads/monthly_perf/holdings/{f.ticker.upper()}.xlsx"
    r = get(url)
    if r.content[:2] != b"PK":
        raise NoData("holdings xlsx not found")
    sheet = next(iter(xlsx_sheets(r.content).values()))
    if not sheet:
        raise NoData("empty workbook")
    hdr = [str(h or "").lower().strip() for h in sheet[0]]
    col = lambda k: hdr.index(k) if k in hdr else None  # noqa: E731
    ci, ct, cw, cs, cd = col("name"), col("ticker"), col("weight"), col("sector"), col("as_of_date")
    if ci is None or cw is None:
        raise NoData(f"unexpected columns {hdr[:8]}")
    rows, as_of = [], ""
    for rr in sheet[1:]:
        nm = str(rr[ci] or "").strip()
        if not nm:
            continue
        tk = "" if ct is None or rr[ct] is None else str(rr[ct]).strip()
        sec = "" if cs is None or rr[cs] is None else str(rr[cs])
        as_of = as_of or (parse_date(rr[cd]) if cd is not None else "")
        hint = "cash" if "cash equiv" in sec.lower() and not FUND_RE.search(nm) else ""
        rows.append(row(tk, nm, num(rr[cw]), asset_class=kind_hint(nm, tk, hint), sector=sec))
    return Result(rows, as_of, url, "full (issuer holdings XLSX, month-end)", "issuer holdings XLSX")


def a_evolve(f: Fund) -> Result:
    url = f"https://evolveetfs.com/wp-content/uploads/holdings/{f.ticker.upper()}.csv"
    r = get(url)
    if r.text.lstrip().startswith("<") or "TICKER" not in r.text[:300]:
        raise NoData("holdings CSV not found")
    lm = r.headers.get("Last-Modified")
    as_of = parsedate_to_datetime(lm).astimezone(dt.timezone(dt.timedelta(hours=-5))).strftime("%Y-%m-%d") if lm else ""
    rows = []
    for d in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig", "replace"))):
        raw = (d.get("TICKER") or "").strip()
        nm = (d.get("SECURITY_NAME") or "").strip()
        ac = "options" if (OPT_RE.search(nm) or re.search(r"\d\d/\d\d/\d\d\s+[CP]\d", raw)) else ""
        w = num(d.get("PORTFOLIO_MWEIGHT"))
        rows.append(row(raw, nm, None if w is None else w * 100, asset_class=ac, sector=d.get("GICS_SECTOR_NAME") or "",
                        country=d.get("COUNTRY") or ""))
    return Result(rows, as_of, url, "full (issuer daily holdings CSV; as-of = file date)", "issuer daily holdings CSV")


_BMO_Q: str | None = None


def a_bmo(f: Fund) -> Result:
    global _BMO_Q
    if _BMO_Q is None:
        _BMO_Q = (HERE / "queries" / "bmo_holdings.graphql").read_text()
    url = "https://df.bmogam.com/api/graphql/etf-funds-production"
    today = dt.date.today().isoformat()
    r = get(url, "POST", json_body={"query": _BMO_Q, "variables": {"locale": "en-US", "entityId": f.ticker + "-a", "effectiveDate": today}})
    wp = (r.json().get("data") or {}).get("webProfiles") or []
    if not wp:
        raise NoData("no BMO webProfile for this ticker")
    p = ((wp[0].get("fund") or {}).get("portfolios") or [None])[0]
    if not p:
        raise NoData("no BMO portfolio")
    as_of = p.get("effectiveDate", "")[:10]
    rows = []
    for h in p.get("allHoldings") or []:
        nm = h.get("holding") or ""
        ac = h.get("assetClass") or ""
        isin = h.get("isin") or ""
        ctry = isin[:2] if re.match(r"^[A-Z]{2}[A-Z0-9]{9}\d$", isin) else ""
        a = h.get("allocation")
        rows.append(row(h.get("ticker") or "", nm, None if a is None else a * 100,
                        asset_class=ac or kind_hint(nm, h.get("ticker") or ""), sector=h.get("sector") or "", country=ctry,
                        coupon=h.get("coupon") or "", maturity=h.get("maturityDate") or ""))
    return Result(rows, as_of, f"{url} (BmoHoldings, entityId={f.ticker}-a)", "full (BMO public fund API)", "issuer GraphQL API")


_CI: dict = {}


def ci_fund_ids() -> dict[str, int]:
    """Ticker -> CI fund_id, read from CI's public ETF daily-prices page (defaultData)."""
    if "ids" not in _CI:
        t = get("https://funds.cifinancial.com/en/funds/daily-prices?tid=10").text
        i = t.find("defaultData = ")
        if i < 0:
            raise NoData("CI ETF list (defaultData) not found")
        d, _ = json.JSONDecoder().raw_decode(t[i + 14:])
        ids = {}
        for x in d.get("10", []):
            fid = (x.get("all_data") or {}).get("fundId")
            if fid:
                ids.setdefault((x.get("fundCode") or "").strip().upper(), fid)
        _CI["ids"] = ids
    return _CI["ids"]


def a_ci(f: Fund) -> Result:
    fid = f.source_key or ci_fund_ids().get(f.ticker.upper())
    if not fid:
        raise NoData("ticker not in CI's ETF list (no fund_id); add it under [refresh.source_keys.ci]")
    if "tok" not in _CI:
        t = get("https://funds.cifinancial.com/en/ajax/footer.html", cache=False).text
        m = re.search(r'name="YII_CSRF_TOKEN" value="([^"]+)"', t)
        if not m:
            raise NoData("CI CSRF token not found")
        _CI["tok"] = m[1]
    r = get("https://funds.cifinancial.com/en/ajax/create-daily-holdings.html", "POST", cache=False,
            data={"YII_CSRF_TOKEN": _CI["tok"], "fund_id": fid}, headers={"X-Requested-With": "XMLHttpRequest"})
    fn = (r.json() or {}).get("filename")
    if not fn:
        raise NoData("CI returned no holdings file")
    txt = get("https://funds.cifinancial.com/en/ajax/download-daily-holdings.html?filename=" + fn, cache=False).content.decode("utf-8-sig", "replace")
    lines = list(csv.reader(io.StringIO(txt)))
    as_of = next((parse_date(ln[0]) for ln in lines[:5] if ln and ln[0].lower().startswith("as of")), "")
    hi = next((i for i, ln in enumerate(lines) if ln and ln[0].strip().lower() == "name"), None)
    if hi is None:
        raise NoData("CI holdings file has no header row")
    hdr = [h.strip().lower() for h in lines[hi]]
    rows = []
    for ln in lines[hi + 1:]:
        if not ln or not ln[0].strip():
            continue
        if len(ln) >= 9 and ln[2].strip().upper() in ("CALL", "PUT"):
            und, ctry, cp, k, exp, nm2 = [x.strip() for x in ln[:6]]
            rows.append(row(f"{und} {exp} {cp[0]}{k}", f"{nm2} {cp} {k} exp {exp}", num(ln[-1]), asset_class="options"))
            continue
        d = dict(zip(hdr, ln))
        nm, seg = d.get("name", ""), d.get("segment description", "")
        rows.append(row(d.get("ticker", ""), nm, num(d.get("percent %")), asset_class=kind_hint(nm, d.get("ticker", ""), seg), sector=seg))
    return Result(rows, as_of, f"https://funds.cifinancial.com/en/ajax/download-daily-holdings.html (fund_id={fid})",
                  "full (CI daily holdings CSV)", "issuer daily holdings CSV (AJAX export)")


def a_rbc(f: Fund) -> Result:
    url = "https://retail.rbc-gam-prod-2.dotcms.cloud/api/content/_search"
    q = {"query": f'+contentType:FDSETFDetailsData +languageId:1 +live:true +conhost:810652ef01a90f44e803cc76d25795ce '
                  f'+FDSETFDetailsData.ticker:"{f.ticker}"', "render": False, "limit": 1, "offset": 0, "depth": 3, "languageId": 1}
    r = get(url, "POST", json_body=q, headers={"Origin": "https://www.rbcgam.com", "Referer": "https://www.rbcgam.com/"})
    c = r.json()["entity"]["jsonObjectView"]["contentlets"]
    if not c:
        raise NoData("no RBC fund record")
    d = c[0]["jsonFDSFundData"]
    d = json.loads(d) if isinstance(d, str) else d
    h = (d.get("portfolio") or {}).get("holdings") or {}
    allh = h.get("allHoldings") or {}
    if isinstance(allh, str):
        allh = json.loads(allh.replace("'", '"'))
    as_of = (d.get("analysisDate") or {}).get("holdings", "")
    rows = [row("", k, num(v)) for k, v in allh.items()]
    return Result(rows, parse_date(as_of), url + f" (FDSETFDetailsData ticker={f.ticker})", "full (RBC public CMS API; names only)",
                  "issuer public CMS JSON API")


_CIBC: dict = {}


def a_cibc(f: Fund) -> Result:
    url = "https://www.cibcassetmanagement.com/resources/etf/CIBC-DAILY-ETF-HOLDING-EN.xlsx"
    if "book" not in _CIBC:
        _CIBC["book"] = xlsx_sheets(get(url).content)
    sh = _CIBC["book"].get(f.ticker)
    if not sh:
        raise NoData("fund sheet not in CIBC daily holdings workbook")
    as_of = parse_date(sh[0][1] if len(sh[0]) > 1 else "")
    rows = []
    for r_ in sh[2:]:
        if not r_ or r_[0] is None or num(r_[1] if len(r_) > 1 else None) is None:
            continue
        rows.append(row("", str(r_[0]), num(r_[1])))
    return Result(rows, as_of, url, "full (CIBC daily holdings XLSX)", "issuer daily holdings XLSX")


def a_globalx(f: Fund) -> Result:
    url = f"https://www.globalx.ca/product/{f.ticker.lower().replace('.', '-')}"
    t = get(url).text
    i = t.find("<!-- TOP HOLDINGS -->")
    if i < 0:
        raise NoData("no Top Holdings section")
    seg = t[i:i + 40000]
    rows, as_of = [], ""
    # Only the fund's OWN top holdings. The page's "Top Underlying Holdings" block is Global X's
    # look-through of the underlying fund; we do our own look-through instead.
    chunk = re.split(r"Top Underlying Holdings", seg, maxsplit=1)[0]
    as_of = parse_date((re.search(r"As at ([A-Za-z]+ \d{1,2}, 20\d\d)", strip(chunk[:3000])) or [None, ""])[1])
    end = chunk.find("Holdings are subject to change")
    chunk = chunk[:end if end > 0 else len(chunk)]
    for c in table_rows(chunk):
        if len(c) >= 2 and num(c[-1]) is not None and c[0].lower() != "security name":
            m = re.search(r"\(([A-Z0-9.]+)\)\s*$", c[0])
            rows.append(row(m[1] if m else "", c[0], num(c[-1])))
    if not rows:
        for nm, w in re.findall(r'<p[^>]*>\s*([^<]{2,120}?)\s*</p>\s*<p[^>]*>\s*(-?[\d.]+%)\s*</p>', chunk):
            rows.append(row("", strip(nm), num(w)))
    if not rows:
        raise NoData("holdings table not parsed")
    return Result(rows, as_of, url, "top holdings only (site publishes top 10)", "issuer fund page HTML (crawl-delay 30 s)")


_BROMPTON: dict = {}


def slug(s: str) -> str:
    s = (s or "").lower().replace("&", "and").replace("u.s.", "u-s").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def brompton_slug(f: Fund) -> str:
    if f.source_key:
        return f.source_key
    if "slugs" not in _BROMPTON:
        t = get("https://www.bromptongroup.com/product-sitemap.xml").text
        _BROMPTON["slugs"] = set(re.findall(r"bromptongroup\.com/product/([a-z0-9-]+)/", t))
    s = slug(f.name)
    if s in _BROMPTON["slugs"]:
        return s
    raise NoData(f"no Brompton product page matching '{s}'; add it under [refresh.source_keys.brompton]")


def a_brompton(f: Fund) -> Result:
    url = f"https://www.bromptongroup.com/product/{brompton_slug(f)}/"
    t = get(url).text
    m = re.search(r"<table[^>]*portfolio_holding_tbls", t)   # (the class name also appears in inline CSS)
    if not m:
        raise NoData("no holdings table")
    i = m.start()
    as_of = parse_date((re.search(r"Summary of Investment Portfolio as at ([A-Za-z]+ \d{1,2}, 20\d\d)", strip(t)) or [None, ""])[1])
    rows = []
    for c in table_rows(t[i:t.find("</table>", i)], "td"):
        c = [x for x in c if x]
        if len(c) >= 2 and num(c[-1]) is not None:
            rows.append(row("", c[0], num(c[-1])))
    return Result(rows, as_of, url, "top holdings (quarterly Summary of Investment Portfolio, top 25)",
                  "issuer fund page HTML (crawl-delay 10 s)")


def a_ninepoint(f: Fund) -> Result:
    key = f.source_key or slug(f.name)
    url = f"https://www.ninepoint.com/funds/{key}/?series=ETF"
    t = get(url).text
    s = strip(t)
    und = (re.search(r"Underlying Stock\*?\*?\s*(.{3,80}?\([A-Z.]{1,6}\))", s) or [None, ""])[1]
    rows, as_of = [], ""
    i = t.find("Underlying Equity Exposure")
    if i > 0:
        as_of = parse_date((re.search(r"As at (\d{1,2}/\d{1,2}/20\d\d)", strip(t[i:i + 3000])) or [None, ""])[1])
        for alt, w in re.findall(r'alt="([^"]*)"[^>]*>.{0,400}?(-?\d+\.\d+)%', t[i:i + 20000], re.S):
            rows.append(row("", alt, num(w)))
    if not rows:
        raise NoData(f"no holdings weights published on fund page (underlying: {und or 'n/a'})")
    return Result(rows, as_of, url, "full (underlying equity exposure on fund page)", "issuer fund page HTML")


def a_purpose(f: Fund) -> Result:
    if not f.source_key:
        raise NoData("no Purpose fund slug; add it under [refresh.source_keys.purpose]")
    url = f"https://www.purposeinvest.com/api/funds/{f.source_key}"
    r = get(url, headers={"Accept": "application/json"})
    try:
        d = r.json()
    except ValueError:
        raise Blocked("non-JSON response from purposeinvest.com (bot challenge)") from None
    port = d.get("portfolio") or {}
    hold = ((port.get("Level4") or {}).get("holdings")) or []
    as_of = parse_date(port.get("dt") or d.get("updated"))
    rows = [row("", h.get("name"), num(h.get("weight")), sector=h.get("sector") or "", country=h.get("geo") or "") for h in hold]
    return Result(rows, as_of, url, "full (Purpose fund API)", "issuer JSON API")


def a_nbi(f: Fund) -> Result:
    url = f"https://www.nbinvestments.ca/prices-and-performance/etfs/{f.ticker.lower()}.html"
    t = get(url).text
    i = t.find("Top 10 holdings")
    if i < 0:
        raise NoData("no Top 10 holdings section")
    as_of = parse_date((re.search(r"As of ([A-Za-z]+ \d{1,2}, 20\d\d)", strip(t[i:i + 2000])) or [None, ""])[1])
    j = t.find("<table", i)
    rows = []
    for c in table_rows(t[j:t.find("</table>", j)]):
        if len(c) >= 2 and num(c[-1]) is not None:
            m = re.search(r"\(([A-Z0-9.]{2,8})\)\s*$", c[0])
            rows.append(row(m[1] if m else "", c[0], num(c[-1]), country="CA" if m and re.match(r"^(NBI|National Bank)", c[0]) else ""))
    return Result(rows, as_of, url, "top 10 holdings only", "issuer fund page HTML")


def a_mulvihill(f: Fund) -> Result:
    url = f"https://mulvihill.com/fact_sheets/Fact_Sheet_{f.ticker.upper()}.pdf"
    r = get(url)
    if not r.content.startswith(b"%PDF"):
        raise NoData("fact sheet PDF not found")
    with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
        fh.write(r.content)
        fh.flush()
        try:
            txt = subprocess.run(["pdftotext", "-layout", fh.name, "-"], capture_output=True, text=True, timeout=60).stdout
        except FileNotFoundError:
            raise NoData("pdftotext (poppler-utils) not installed") from None
    i = txt.find("Portfolio Holdings")
    if i < 0:
        raise NoData("no Portfolio Holdings block in fact sheet")
    as_of = parse_date((re.search(r"(?:as at|ended)\s+(\d{1,2}/\d{1,2}/20\d\d|[A-Za-z]+ \d{1,2}, 20\d\d)", txt, re.I) or [None, ""])[1])
    rows = []
    for line in txt[i:].splitlines()[1:40]:
        m = re.match(r"^\s{0,4}(\S.{2,45}?)\s{2,}(-?\d{1,3}\.\d)%", line)   # left column only
        if m:
            rows.append(row("", re.sub(r"\s+\d+%$", "", m[1].strip()), num(m[2])))
        elif rows and re.match(r"^\S", line) and re.search(r"(Fund Facts|Performance|Distribution)", line):
            break
    return Result(rows, as_of, url, "top holdings (monthly fact-sheet PDF)", "issuer fact-sheet PDF (text)")


def a_guardian(f: Fund) -> Result:
    url = f"https://www.guardiancapital.com/investmentsolutions/funds/{f.ticker.lower()}/"
    t = get(url).text
    i = t.find("Top Holdings")
    if i < 0:
        raise NoData("no Top Holdings section")
    as_of = parse_date((re.search(r"As of (\d{1,2}/\d{1,2}/20\d\d)", strip(t[i:i + 1500])) or [None, ""])[1])
    j = t.find("<table", i)
    rows = [row("", c[1], num(c[-1])) for c in table_rows(t[j:t.find("</table>", j)], "td") if len(c) >= 3 and num(c[-1]) is not None]
    return Result(rows, as_of, url, "top holdings only", "issuer fund page HTML")


def a_firsttrust(f: Fund) -> Result:
    url = f"https://www.firsttrust.ca/Retail/Etf/EtfHoldingsListing.aspx?Ticker={f.ticker}"
    t = get(url).text
    as_of = (re.search(r"as at (\d{4}-\d\d-\d\d)", strip(t)) or [None, ""])[1]
    rows = []
    for tb in re.findall(r"<table.*?</table>", t, re.S):
        rs = table_rows(tb)
        if rs and any("% of Net Assets" in x for x in rs[0]):
            wi = [j for j, c in enumerate(rs[0]) if "% of Net Assets" in c][0]
            rows += [row("", r_[0], num(r_[wi])) for r_ in rs[1:] if len(r_) == len(rs[0]) and num(r_[wi]) is not None]
    if not rows:
        raise NoData("holdings listing not available on First Trust page")
    return Result(rows, as_of, url, "full (issuer holdings listing, complete)", "issuer holdings listing HTML")


_ISH: dict = {}


def a_ishares(f: Fund) -> Result:
    if "pages" not in _ISH:
        u = ("https://www.blackrock.com/ca/investors/en/product-screener/product-screener-v3.1.jsn?dcrPath=/templatedata/"
             "config/product-screener-v3/data/en/ca-one/product-screener-backend-config&siteEntryPassthrough=true")
        _ISH["pages"] = {(v.get("localExchangeTicker") or "").upper(): v.get("productPageUrl") for v in get(u).json().values()}
    page = _ISH["pages"].get(f.ticker.upper())
    if not page:
        raise NoData("ticker not in BlackRock Canada product list")
    url = f"https://www.blackrock.com{page}/1464253357814.ajax?fileType=csv&fileName={f.ticker}_holdings&dataType=fund"
    lines = get(url).content.decode("utf-8-sig", "replace").splitlines()
    as_of = parse_date(lines[0].split(",", 1)[1].strip('" ')) if lines and "as of" in lines[0] else ""
    hi = next((i for i, x in enumerate(lines) if x.startswith("Ticker,") or x.startswith("Name,")), None)
    if hi is None:
        raise NoData("holdings CSV has no header row")
    rows, section = [], 0
    for r_ in csv.DictReader(io.StringIO("\n".join(lines[hi:]))):
        if (r_.get("Asset Class") or "").strip() == "Asset Class":   # repeated header = underlying fund's block
            section += 1
            continue
        w = num(r_.get("Weight (%)"))
        if w is None or not (r_.get("Name") or r_.get("Ticker")):
            continue
        rows.append(row(r_.get("Ticker") or "", r_.get("Name") or "", w, asset_class=r_.get("Asset Class") or "",
                        sector=r_.get("Sector") or "", country=r_.get("Location") or "",
                        coupon=r_.get("Coupon (%)") or "", maturity=r_.get("Maturity") or "", section=section))
    return Result(rows, as_of, url, "full (iShares holdings CSV)", "issuer holdings CSV")


def a_unsupported(f: Fund) -> Result:
    """Issuers whose sites do not publish usable holdings to scripts. Reasons live in mappings.toml."""
    reasons = load_config().get("refresh", {}).get("unsupported", {})
    why = reasons.get(f.adapter, "no adapter for this issuer yet")
    if why.lower().startswith("blocked"):
        raise Blocked(why)
    raise NoData(why)


ADAPTERS = {
    "hamilton": a_hamilton, "harvest": a_harvest, "evolve": a_evolve, "bmo": a_bmo, "ci": a_ci, "rbc": a_rbc,
    "cibc": a_cibc, "globalx": a_globalx, "brompton": a_brompton, "ninepoint": a_ninepoint, "purpose": a_purpose,
    "nbi": a_nbi, "mulvihill": a_mulvihill, "guardian": a_guardian, "firsttrust": a_firsttrust, "ishares": a_ishares,
}


def fetch(f: Fund) -> Result:
    fn = ADAPTERS.get(f.adapter, a_unsupported)
    res = fn(f)
    skip = re.compile(r"^(total|totals?\s+net assets?)\b", re.I)
    res.rows = [r for r in res.rows if (r["holding_name"] or r["holding_ticker"]) and r["weight_pct"] is not None
                and not skip.match(r["holding_name"])]
    if not res.rows:
        raise NoData("parsed 0 holdings rows")
    return res
