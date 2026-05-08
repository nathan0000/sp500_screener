"""
stock_screener/screener.py
==========================
Fundamental stock screener with dual data sources:
  - Source 1: Yahoo Finance  (public API, no key required)
  - Source 2: IBKR TWS/Gateway  (requires local TWS or IB Gateway running)

Scoring is powered by Claude AI via the Anthropic API.

Usage:
    python screener.py --mode growth --source yahoo --top 10
    python screener.py --mode value  --source ibkr  --top 10 --ibkr-port 7497
    python screener.py --mode both   --source yahoo --universe sp500 --sector technology
    python screener.py --demo        # runs with built-in sample data (no API keys needed)
"""

import argparse
import csv
import http.client
import json
import os
import ssl
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional

# ─────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL   = "claude-sonnet-4-20250514"

UNIVERSES = {
    "sp500": [
        "AAPL","MSFT","NVDA","AMZN","GOOGL","META","BRK-B","TSLA","JPM","V",
        "UNH","XOM","JNJ","PG","MA","HD","CVX","LLY","MRK","PEP",
        "ABBV","KO","AVGO","COST","WMT","BAC","CRM","TMO","CSCO","ABT",
        "ACN","MCD","DHR","LIN","ADBE","DIS","NFLX","TXN","VZ","CMCSA",
        "NKE","PM","INTC","ORCL","RTX","HON","AMGN","IBM","CAT","GS",
    ],
    "nasdaq100": [
        "AAPL","MSFT","NVDA","AMZN","META","TSLA","AVGO","ADBE","COST","CSCO",
        "NFLX","GOOGL","INTC","QCOM","INTU","AMAT","MU","LRCX","KLAC","SNPS",
        "CDNS","MRVL","REGN","GILD","VRTX","ISRG","ADP","MNST","PYPL","PANW",
    ],
    "russell1000": [
        "AAPL","MSFT","NVDA","AMZN","GOOGL","META","BRK-B","TSLA","JPM","V",
        "UNH","XOM","JNJ","PG","MA","HD","CVX","LLY","MRK","PEP",
        "PYPL","SQ","UBER","DOCU","ZM","ROKU","SPOT","PINS","SNAP","TWLO",
    ],
    "custom": [],  # populated from --tickers arg
}

SECTOR_KEYWORDS = {
    "technology":   ["tech","software","semiconductor","internet","data"],
    "healthcare":   ["pharma","biotech","health","medical","drug"],
    "financials":   ["bank","insurance","financial","invest","capital"],
    "consumer":     ["retail","consumer","food","beverage","apparel"],
    "industrials":  ["aerospace","defense","industrial","manufactur","transport"],
    "energy":       ["oil","gas","energy","petroleum","refin"],
}

# ─────────────────────────────────────────────
# Data model
# ─────────────────────────────────────────────

@dataclass
class Fundamentals:
    ticker: str
    name: str               = ""
    sector: str             = ""
    industry: str           = ""
    market_cap: float       = None   # USD
    # Growth metrics
    revenue_growth_yoy: float  = None   # decimal e.g. 0.15 = 15%
    earnings_growth_yoy: float = None
    revenue_growth_qoq: float  = None
    earnings_growth_qoq: float = None
    gross_margin: float        = None
    operating_margin: float    = None
    net_margin: float          = None
    roe: float                 = None   # return on equity
    roa: float                 = None   # return on assets
    roic: float                = None   # return on invested capital
    # Value metrics
    trailing_pe: float     = None
    forward_pe: float      = None
    peg_ratio: float       = None
    price_to_book: float   = None
    price_to_sales: float  = None
    ev_to_ebitda: float    = None
    dividend_yield: float  = None
    free_cash_flow: float  = None   # USD
    # Health metrics
    current_ratio: float   = None
    debt_to_equity: float  = None
    beta: float            = None
    # Source metadata
    data_source: str       = "yahoo"
    fetched_at: str        = ""

    def to_dict(self):
        d = asdict(self)
        # format floats nicely for prompt
        for k, v in d.items():
            if isinstance(v, float) and v is not None:
                if k in ("market_cap", "free_cash_flow"):
                    d[k] = f"${v/1e9:.2f}B" if abs(v) >= 1e9 else f"${v/1e6:.1f}M"
                elif k in ("revenue_growth_yoy","earnings_growth_yoy","revenue_growth_qoq",
                           "earnings_growth_qoq","gross_margin","operating_margin",
                           "net_margin","roe","roa","roic","dividend_yield"):
                    d[k] = f"{v*100:.1f}%"
                elif k in ("trailing_pe","forward_pe","peg_ratio","price_to_book",
                           "price_to_sales","ev_to_ebitda","current_ratio",
                           "debt_to_equity","beta"):
                    d[k] = round(v, 2)
        return d


@dataclass
class ScoredStock:
    ticker: str
    name: str
    sector: str
    score: float
    score_type: str           # "growth" or "value"
    rationale: str
    highlights: dict          = field(default_factory=dict)
    fundamentals: Fundamentals = None


# ─────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────

def _https_get(host: str, path: str, headers: dict = None, timeout: int = 10) -> dict:
    """Raw HTTPS GET via http.client (no third-party libs)."""
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, context=ctx, timeout=timeout)
    h = {"User-Agent": "Mozilla/5.0 (compatible; StockScreener/1.0)"}
    if headers:
        h.update(headers)
    conn.request("GET", path, headers=h)
    resp = conn.getresponse()
    body = resp.read().decode("utf-8", errors="replace")
    conn.close()
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status} from {host}{path}")
    return json.loads(body)


def _post_json(host: str, path: str, payload: dict, headers: dict = None, timeout: int = 60) -> dict:
    """Raw HTTPS POST with JSON body."""
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, context=ctx, timeout=timeout)
    body = json.dumps(payload).encode("utf-8")
    h = {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "User-Agent": "StockScreener/1.0",
    }
    if headers:
        h.update(headers)
    conn.request("POST", path, body=body, headers=h)
    resp = conn.getresponse()
    result = resp.read().decode("utf-8", errors="replace")
    conn.close()
    if resp.status not in (200, 201):
        raise RuntimeError(f"HTTP {resp.status}: {result[:300]}")
    return json.loads(result)


def progress(msg: str, symbol: str = "●"):
    """Print a progress line."""
    print(f"  {symbol}  {msg}", flush=True)


def header(title: str):
    w = 70
    print("\n" + "━" * w)
    print(f"  {title}")
    print("━" * w)


# ─────────────────────────────────────────────
# Shared HTTP helper
# ─────────────────────────────────────────────

def _url_get(url: str, headers: dict = None, timeout: int = 15,
             retries: int = 3, backoff: float = 2.0) -> bytes:
    """
    GET with retry + exponential backoff.
    Raises urllib.error.HTTPError on final failure.
    Respects Retry-After header on 429.
    """
    import http.cookiejar
    default_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/html, */*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    }
    if headers:
        default_headers.update(headers)

    ctx = ssl.create_default_context()
    last_exc = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=default_headers)
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last_exc = e
            if e.code == 429:
                retry_after = int(e.headers.get("Retry-After", backoff * (2 ** attempt)))
                wait = min(retry_after, 60)
                progress(f"Rate limited (429) — waiting {wait}s before retry {attempt+1}/{retries}", "⏳")
                time.sleep(wait)
            elif e.code in (401, 403):
                raise  # Auth errors won't improve with retry
            else:
                time.sleep(backoff * (2 ** attempt))
        except Exception as e:
            last_exc = e
            time.sleep(backoff * (2 ** attempt))
    raise last_exc or RuntimeError(f"Failed to fetch {url}")


# ─────────────────────────────────────────────
# Data Source 1 — SEC EDGAR  (primary, always free)
# ─────────────────────────────────────────────
#
# SEC EDGAR Company Facts API:
#   https://data.sec.gov/api/xbrl/companyfacts/CIK{10-digit}.json
#
# Contains every XBRL-tagged financial fact a company has ever filed
# with the SEC — income statement, balance sheet, cash flow, all periods.
# Completely free, no API key, no auth. Rate limit: 10 req/sec per IP.
# Required header: User-Agent must identify you (name + email).
#
# CIK lookup:  https://efts.sec.gov/LATEST/search-index?q=%22AAPL%22&forms=10-K
# Tickers map: https://www.sec.gov/files/company_tickers.json

class SECEdgarSource:
    """
    Fetches fundamental data from the SEC EDGAR XBRL API.

    Data coverage: All US-listed companies that file with the SEC.
    Updated:       Within days of each 10-K / 10-Q filing.
    Metrics:       Revenue, net income, assets, equity, FCF, shares, EPS and more.
    Limitations:   No real-time price data → P/E, P/B, EV/EBITDA need price overlay.
                   We compute price-based ratios using the Yahoo Finance quote endpoint
                   (a lightweight single call that is much more reliable than quoteSummary).
    """

    EDGAR_HEADERS = {
        "User-Agent": "StockScreener research@stockscreener.local",
        "Accept":     "application/json",
    }

    def __init__(self):
        self._ticker_to_cik: dict = {}   # e.g. "AAPL" -> "0000320193"
        self._cik_map_loaded = False

    # ── CIK lookup ────────────────────────────────────────────────────

    def _load_cik_map(self):
        """Download the full SEC ticker→CIK map (≈1MB JSON, cached in memory)."""
        if self._cik_map_loaded:
            return
        progress("Loading SEC EDGAR ticker map...", "📋")
        try:
            raw = _url_get(
                "https://www.sec.gov/files/company_tickers.json",
                headers=self.EDGAR_HEADERS, timeout=20
            )
            data = json.loads(raw)
            # Format: {0: {cik_str, ticker, title}, 1: {...}, ...}
            for entry in data.values():
                ticker = entry.get("ticker", "").upper()
                cik    = str(entry.get("cik_str", "")).zfill(10)
                if ticker:
                    self._ticker_to_cik[ticker] = cik
            progress(f"SEC map loaded — {len(self._ticker_to_cik)} tickers", "✓")
            self._cik_map_loaded = True
        except Exception as e:
            progress(f"CIK map load failed: {e} — EDGAR source unavailable", "✗")

    def _cik(self, ticker: str) -> Optional[str]:
        self._load_cik_map()
        return self._ticker_to_cik.get(ticker.upper())

    # ── EDGAR facts fetch ─────────────────────────────────────────────

    def _fetch_facts(self, cik: str) -> Optional[dict]:
        """Fetch the full XBRL company facts JSON for a given CIK."""
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
        try:
            raw = _url_get(url, headers=self.EDGAR_HEADERS, timeout=20, retries=3)
            return json.loads(raw)
        except Exception:
            return None

    # ── Price fetch — tries multiple free endpoints ───────────────────

    def _fetch_price_data(self, ticker: str) -> dict:
        """
        Fetch current stock price + basic market data.
        Tries multiple endpoints in order; returns whatever succeeds.

        Returns dict with any subset of:
          price, market_cap, trailing_pe, forward_pe, beta,
          dividend_yield, shares_outstanding
        """
        enc = urllib.parse.quote(ticker)
        result = {}

        # ── Attempt 1: Yahoo Finance v8 chart (lightweight, often works) ──
        try:
            import http.cookiejar
            jar    = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0.0.0 Safari/537.36")

            # Prime cookies
            req = urllib.request.Request(
                "https://finance.yahoo.com/",
                headers={"User-Agent": ua, "Accept": "text/html,*/*",
                         "Accept-Language": "en-US,en;q=0.9"}
            )
            with opener.open(req, timeout=8):
                pass
            time.sleep(0.3)

            cookie_str = "; ".join(f"{c.name}={c.value}" for c in jar
                                    if c.domain and "yahoo" in c.domain)

            # Get crumb
            crumb = ""
            try:
                crumb_req = urllib.request.Request(
                    "https://query1.finance.yahoo.com/v1/test/getcrumb",
                    headers={"User-Agent": ua, "Cookie": cookie_str}
                )
                with opener.open(crumb_req, timeout=6) as r:
                    crumb = r.read().decode().strip()
            except Exception:
                pass

            # Fetch chart
            for host in ["query1", "query2"]:
                url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{enc}"
                       f"?interval=1d&range=1d")
                if crumb:
                    url += f"&crumb={urllib.parse.quote(crumb)}"
                hdrs = {"User-Agent": ua, "Accept": "application/json",
                        "Referer": "https://finance.yahoo.com/"}
                if cookie_str:
                    hdrs["Cookie"] = cookie_str
                try:
                    raw  = _url_get(url, headers=hdrs, timeout=10, retries=1, backoff=2.0)
                    data = json.loads(raw)
                    meta = (data.get("chart", {}).get("result") or [{}])[0].get("meta", {})
                    if meta.get("regularMarketPrice"):
                        result["price"]            = meta.get("regularMarketPrice")
                        result["market_cap"]       = meta.get("marketCap")
                        result["trailing_pe"]      = meta.get("trailingPE")
                        result["forward_pe"]       = meta.get("forwardPE") or meta.get("forwardEps")
                        result["beta"]             = meta.get("beta") or meta.get("beta3Year")
                        result["dividend_yield"]   = (meta.get("dividendYield")
                                                       or meta.get("trailingAnnualDividendYield"))
                        result["shares_outstanding"] = meta.get("sharesOutstanding")
                        result["name"]             = meta.get("longName") or meta.get("shortName", "")
                        return result   # got everything, done
                except Exception:
                    continue
        except Exception:
            pass

        # ── Attempt 2: Yahoo Finance v7 quote (different path, different rate limit bucket) ──
        try:
            url  = f"https://query1.finance.yahoo.com/v7/finance/quote?symbols={enc}&fields=regularMarketPrice,marketCap,trailingPE,forwardPE,beta,dividendYield,sharesOutstanding,longName"
            hdrs = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
            raw  = _url_get(url, headers=hdrs, timeout=10, retries=1, backoff=2.0)
            data = json.loads(raw)
            q    = ((data.get("quoteResponse", {}).get("result") or [{}])[0])
            if q.get("regularMarketPrice"):
                result["price"]              = q.get("regularMarketPrice")
                result["market_cap"]         = q.get("marketCap")
                result["trailing_pe"]        = q.get("trailingPE")
                result["forward_pe"]         = q.get("forwardPE")
                result["beta"]               = q.get("beta")
                result["dividend_yield"]     = q.get("dividendYield") or q.get("trailingAnnualDividendYield")
                result["shares_outstanding"] = q.get("sharesOutstanding")
                result["name"]               = q.get("longName") or q.get("shortName", "")
                return result
        except Exception:
            pass

        # ── Attempt 3: Stooq (no auth, no rate limit, basic OHLC) ──
        try:
            stooq_ticker = ticker.lower().replace("-", ".")
            url  = f"https://stooq.com/q/d/l/?s={stooq_ticker}.us&i=d"
            hdrs = {"User-Agent": "Mozilla/5.0"}
            raw  = _url_get(url, headers=hdrs, timeout=8, retries=1, backoff=1.0)
            lines = raw.decode().strip().split("\n")
            # CSV: Date,Open,High,Low,Close,Volume
            if len(lines) >= 2:
                last = lines[-1].split(",")
                if len(last) >= 5:
                    result["price"] = float(last[4])   # Close price
        except Exception:
            pass

        return result   # may be empty {} if all attempts fail

    # ── XBRL metric extractor ─────────────────────────────────────────

    @staticmethod
    def _period_days(entry: dict) -> int:
        """Number of calendar days covered by an XBRL entry."""
        try:
            from datetime import date
            start = date.fromisoformat(entry["start"])
            end   = date.fromisoformat(entry["end"])
            return (end - start).days
        except Exception:
            return 0

    @classmethod
    def _annual_entries(cls, facts: dict, namespace: str, concept: str) -> list:
        """
        Return deduplicated annual entries for a concept, sorted newest-first.

        Key fixes vs naive approach:
        1. Only keep entries whose period spans 330–400 days (true annual window).
           This eliminates quarterly values (≈90 days) and YTD cumulations that
           EDGAR sometimes tags as 10-K.
        2. Deduplicate by fiscal-year-end date, keeping the most recently filed
           version (highest 'filed' date) in case of amendments.
        3. Fall back to 10-Q twelve-month periods if no 10-K entries survive.
        """
        try:
            units    = facts["facts"][namespace][concept]["units"]
            unit_key = next(iter(units))
            raw      = units[unit_key]
        except (KeyError, StopIteration):
            return []

        # Annual window: 330-400 days covers fiscal years that don't start Jan 1
        def is_annual(e):
            return (e.get("form") in ("10-K", "20-F")
                    and e.get("val") is not None
                    and 330 <= cls._period_days(e) <= 400)

        annual = [e for e in raw if is_annual(e)]

        # Deduplicate: group by end-date, keep latest filed
        by_end = {}
        for e in annual:
            end = e.get("end", "")
            if end not in by_end or e.get("filed","") > by_end[end].get("filed",""):
                by_end[end] = e

        result = sorted(by_end.values(), key=lambda e: e.get("end",""), reverse=True)

        # If no clean annual entries, try 10-Q with ~365-day period (some companies
        # report trailing-twelve-months this way)
        if not result:
            ttm = [e for e in raw
                   if e.get("form") == "10-Q"
                   and e.get("val") is not None
                   and 330 <= cls._period_days(e) <= 400]
            by_end = {}
            for e in ttm:
                end = e.get("end","")
                if end not in by_end or e.get("filed","") > by_end[end].get("filed",""):
                    by_end[end] = e
            result = sorted(by_end.values(), key=lambda e: e.get("end",""), reverse=True)

        return result

    @classmethod
    def _latest_annual(cls, facts: dict, namespace: str, concept: str) -> Optional[float]:
        """Most recent clean annual value for a concept."""
        entries = cls._annual_entries(facts, namespace, concept)
        return float(entries[0]["val"]) if entries else None

    @classmethod
    def _two_year_growth(cls, facts: dict, namespace: str, concept: str) -> Optional[float]:
        """
        YoY growth between the two most recent *distinct fiscal years*.
        Returns decimal (0.05 = 5% growth). Guards against comparing same year twice.
        """
        entries = cls._annual_entries(facts, namespace, concept)
        if len(entries) < 2:
            return None

        # Ensure the two entries are at least 300 days apart (different fiscal years)
        from datetime import date
        try:
            d0 = date.fromisoformat(entries[0]["end"])
            d1 = date.fromisoformat(entries[1]["end"])
            if abs((d0 - d1).days) < 300:
                # Same fiscal year — look further back
                for i in range(2, len(entries)):
                    d1 = date.fromisoformat(entries[i]["end"])
                    if abs((d0 - d1).days) >= 300:
                        entries = [entries[0], entries[i]]
                        break
                else:
                    return None
        except Exception:
            return None

        current  = float(entries[0]["val"])
        previous = float(entries[1]["val"])
        if previous == 0:
            return None
        growth = (current - previous) / abs(previous)
        # Sanity cap: growth > 500% or < -90% is almost certainly a data artefact
        if growth > 5.0 or growth < -0.9:
            return None
        return growth

    # ── Build Fundamentals from EDGAR + Yahoo price ───────────────────

    def _build(self, ticker: str, facts: dict, meta: dict) -> Fundamentals:
        la  = self._latest_annual
        g2  = self._two_year_growth
        ae  = self._annual_entries
        f   = facts  # shorthand

        # ── Revenue (try multiple GAAP concepts, pick whichever has clean data) ──
        rev_concepts = [
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
        ]
        rev_entries = []
        for c in rev_concepts:
            rev_entries = ae(f, "us-gaap", c)
            if rev_entries:
                break

        revenue = float(rev_entries[0]["val"]) if rev_entries else None

        # ── YoY revenue growth (same concept both years) ──
        rev_growth = None
        for c in rev_concepts:
            rev_growth = g2(f, "us-gaap", c)
            if rev_growth is not None:
                break

        # ── Income statement — use entries aligned to same fiscal year-end as revenue ──
        fy_end = rev_entries[0]["end"] if rev_entries else None

        def get_same_fy(concept_list: list) -> Optional[float]:
            """Get value from the same fiscal year as revenue to avoid cross-period errors."""
            for concept in concept_list:
                entries = ae(f, "us-gaap", concept)
                if not entries:
                    continue
                # Prefer entry matching revenue FY end (within 5 days)
                if fy_end:
                    from datetime import date
                    try:
                        fy = date.fromisoformat(fy_end)
                        for e in entries:
                            d = date.fromisoformat(e["end"])
                            if abs((d - fy).days) <= 5:
                                return float(e["val"])
                    except Exception:
                        pass
                # Fallback: just take most recent
                return float(entries[0]["val"])
            return None

        net_income   = get_same_fy(["NetIncomeLoss"])
        gross_profit = get_same_fy(["GrossProfit"])
        op_income    = get_same_fy(["OperatingIncomeLoss"])
        op_cf        = get_same_fy(["NetCashProvidedByUsedInOperatingActivities"])
        capex        = get_same_fy(["PaymentsToAcquirePropertyPlantAndEquipment"])
        total_assets  = get_same_fy(["Assets"])
        total_equity  = get_same_fy(["StockholdersEquity",
                                     "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"])
        total_debt    = get_same_fy(["LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"])
        current_assets = get_same_fy(["AssetsCurrent"])
        current_liab   = get_same_fy(["LiabilitiesCurrent"])

        fcf = (op_cf - abs(capex)) if (op_cf is not None and capex is not None) else op_cf

        shares = get_same_fy(["CommonStockSharesOutstanding",
                               "EntityCommonStockSharesOutstanding"])

        # ── Compute ratios (all from same fiscal year) ──
        def safe_div(num, den, scale=1.0):
            if num is not None and den and den != 0:
                return num / den * scale
            return None

        gross_margin  = safe_div(gross_profit, revenue)
        op_margin     = safe_div(op_income, revenue)
        net_margin    = safe_div(net_income, revenue)
        roe           = safe_div(net_income, total_equity) if (total_equity and total_equity > 0) else None
        roa           = safe_div(net_income, total_assets) if (total_assets and total_assets > 0) else None
        current_ratio = safe_div(current_assets, current_liab) if (current_liab and current_liab > 0) else None
        de_ratio      = safe_div(total_debt, total_equity, scale=100) if (total_equity and total_equity > 0) else None

        # Sanity-check margins: must be between -2.0 and 2.0 (i.e. -200% to 200%)
        def sane_margin(v):
            return v if (v is not None and -2.0 <= v <= 2.0) else None

        gross_margin = sane_margin(gross_margin)
        op_margin    = sane_margin(op_margin)
        net_margin   = sane_margin(net_margin)

        earnings_growth = g2(f, "us-gaap", "NetIncomeLoss")

        # ── Price data overlay (Yahoo → Stooq → EDGAR-computed) ──────
        pdata = meta   # already fetched by caller

        price       = pdata.get("price")
        mkt_cap     = pdata.get("market_cap")
        trailing_pe = pdata.get("trailing_pe")
        forward_pe  = pdata.get("forward_pe")
        beta        = pdata.get("beta")
        div_yield   = pdata.get("dividend_yield")
        price_shares = pdata.get("shares_outstanding")

        # Use EDGAR shares if Yahoo didn't give us any
        eff_shares = price_shares or shares

        # ── Compute price-based ratios from EDGAR when Yahoo unavailable ──

        # Market cap: price × shares (both from EDGAR if needed)
        if not mkt_cap and price and eff_shares:
            mkt_cap = price * eff_shares

        # Trailing P/E: price / (net_income / shares)
        if not trailing_pe and price and net_income and eff_shares and eff_shares > 0:
            eps = net_income / eff_shares
            if eps > 0:
                trailing_pe = price / eps

        # If we still have no price, derive an implied P/E from EDGAR EPS data
        if not trailing_pe and net_income and eff_shares and mkt_cap and eff_shares > 0:
            eps = net_income / eff_shares
            if eps > 0:
                implied_price = mkt_cap / eff_shares
                trailing_pe   = implied_price / eps

        # P/B: market_cap / total_equity  (or price / book_per_share)
        pb = None
        if mkt_cap and total_equity and total_equity > 0:
            pb = mkt_cap / total_equity
        elif price and eff_shares and total_equity and eff_shares > 0 and total_equity > 0:
            book_per_share = total_equity / eff_shares
            pb = price / book_per_share

        # P/S: market_cap / revenue
        ps = None
        if mkt_cap and revenue and revenue > 0:
            ps = mkt_cap / revenue

        # Dividend yield from EDGAR cash flow statement if Yahoo didn't supply it
        if not div_yield:
            divs_paid = get_same_fy(["PaymentsOfDividends",
                                      "PaymentsOfDividendsCommonStock",
                                      "PaymentsOfDividendsAndDividendEquivalentsOnCommonStockAndRestrictedStockUnits"])
            if divs_paid and mkt_cap and mkt_cap > 0:
                div_yield = abs(divs_paid) / mkt_cap   # decimal e.g. 0.005 = 0.5%

        # Sanity check ratios
        if trailing_pe and (trailing_pe <= 0 or trailing_pe > 500):
            trailing_pe = None
        if pb and (pb <= 0 or pb > 200):
            pb = None
        if div_yield and (div_yield < 0 or div_yield > 0.30):
            div_yield = None

        # ── Entity name from EDGAR top-level, Yahoo as preferred override ──
        name = (facts.get("entityName")          # EDGAR's official legal name
                or pdata.get("name")
                or ticker)
        if pdata.get("name"):
            name = pdata["name"]

        sector   = pdata.get("sector", "")
        industry = pdata.get("industry", "")

        return Fundamentals(
            ticker              = ticker,
            name                = name,
            sector              = sector,
            industry            = industry,
            market_cap          = mkt_cap,
            revenue_growth_yoy  = rev_growth,
            earnings_growth_yoy = earnings_growth,
            gross_margin        = gross_margin,
            operating_margin    = op_margin,
            net_margin          = net_margin,
            roe                 = roe,
            roa                 = roa,
            trailing_pe         = trailing_pe,
            forward_pe          = forward_pe,
            peg_ratio           = None,
            price_to_book       = pb,
            price_to_sales      = ps,
            ev_to_ebitda        = None,   # needs cash balance; skipped for accuracy
            dividend_yield      = div_yield,
            free_cash_flow      = fcf,
            current_ratio       = current_ratio,
            debt_to_equity      = de_ratio,
            beta                = beta,
            data_source         = "sec_edgar" + ("+yahoo_price" if pdata.get("price") else "+edgar_ratios"),
            fetched_at          = datetime.utcnow().isoformat(),
        )

    # ── Public API ────────────────────────────────────────────────────

    def fetch(self, ticker: str) -> Optional[Fundamentals]:
        cik = self._cik(ticker)
        if not cik:
            progress(f"  ✗  {ticker}: not found in SEC EDGAR (non-US or delisted?)", "")
            return None

        facts = self._fetch_facts(cik)
        if not facts:
            progress(f"  ✗  {ticker}: EDGAR facts unavailable", "")
            return None

        pdata = self._fetch_price_data(ticker)  # best-effort price overlay
        src   = "yahoo" if pdata.get("price") else "edgar-only"
        if not pdata.get("price"):
            progress(f"  ⚠  {ticker}: price unavailable — ratios computed from EDGAR only", "")
        return self._build(ticker, facts, pdata)

    def fetch_batch(self, tickers: list, delay: float = 0.15) -> list:
        """
        SEC EDGAR: 10 req/sec max. 0.15s delay = ~6 req/sec (conservative).
        Price fetch is a separate call per ticker with its own retry logic.
        """
        self._load_cik_map()
        results = []
        for i, ticker in enumerate(tickers):
            progress(f"[{i+1}/{len(tickers)}] {ticker}", "↓")
            f = self.fetch(ticker)
            if f:
                results.append(f)
            time.sleep(delay)
        return results


# ─────────────────────────────────────────────
# Data Source 2a — Yahoo Finance (with proper auth + backoff)
# ─────────────────────────────────────────────

class YahooFinanceSource:
    """
    Yahoo Finance quoteSummary — full fundamentals including analyst estimates.
    Used as standalone source or as a richer overlay on top of SEC EDGAR.

    Auth flow (required since 2023):
      1. GET finance.yahoo.com  → sets A1/A3 session cookies
      2. GET /v1/test/getcrumb  → exchange cookies for a crumb token
      3. All quoteSummary calls include Cookie + &crumb= param

    Rate limiting: Yahoo 429s aggressively from IP addresses that hammer it.
    Strategy: single shared session + 1.5s inter-request delay + exponential
    backoff on 429 (respects Retry-After header).
    """

    MODULES = ("financialData,defaultKeyStatistics,"
               "summaryDetail,assetProfile")

    def __init__(self):
        self._crumb      = None
        self._cookie_str = ""
        self._opener     = None
        self._session_ok = False

    # ── Session / auth ────────────────────────────────────────────────

    def _init_session(self) -> bool:
        import http.cookiejar
        try:
            progress("Initialising Yahoo Finance session (cookie + crumb)...", "🔑")
            jar    = http.cookiejar.CookieJar()
            ctx    = ssl.create_default_context()
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(jar)
            )
            self._opener = opener

            ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0.0.0 Safari/537.36")

            # 1. Main page → cookies
            req = urllib.request.Request(
                "https://finance.yahoo.com/",
                headers={"User-Agent": ua, "Accept": "text/html,*/*",
                         "Accept-Language": "en-US,en;q=0.9"}
            )
            with opener.open(req, timeout=12):
                pass
            time.sleep(0.8)  # let cookies settle

            self._cookie_str = "; ".join(
                f"{c.name}={c.value}" for c in jar
                if c.domain and "yahoo" in c.domain
            )

            # 2. Crumb
            crumb_req = urllib.request.Request(
                "https://query1.finance.yahoo.com/v1/test/getcrumb",
                headers={"User-Agent": ua,
                         "Accept": "text/plain,*/*",
                         "Cookie": self._cookie_str}
            )
            with opener.open(crumb_req, timeout=10) as r:
                self._crumb = r.read().decode().strip()

            if self._crumb:
                progress(f"Yahoo session ready (crumb={self._crumb[:6]}...)", "✓")
                self._session_ok = True
                return True
            else:
                progress("Yahoo crumb empty — rate limited or blocked", "⚠")
                return False

        except Exception as e:
            progress(f"Yahoo session failed ({type(e).__name__}: {e})", "⚠")
            return False

    # ── Request helper ────────────────────────────────────────────────

    def _get(self, url: str, timeout: int = 15) -> Optional[dict]:
        ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36")
        hdrs = {
            "User-Agent": ua,
            "Accept": "application/json,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://finance.yahoo.com/",
        }
        if self._cookie_str:
            hdrs["Cookie"] = self._cookie_str

        for attempt in range(3):
            try:
                ctx = ssl.create_default_context()
                req = urllib.request.Request(url, headers=hdrs)
                opener = self._opener or urllib.request.build_opener()
                with opener.open(req, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After", 10 * (2 ** attempt)))
                    wait = min(wait, 90)
                    progress(f"Yahoo 429 — waiting {wait}s (attempt {attempt+1}/3)", "⏳")
                    time.sleep(wait)
                elif e.code in (401, 403):
                    return None  # auth failure — won't improve with retry
                else:
                    time.sleep(3 * (2 ** attempt))
            except Exception:
                time.sleep(2 * (2 ** attempt))
        return None

    # ── Fetch quoteSummary ────────────────────────────────────────────

    def _fetch_quote_summary(self, ticker: str) -> Optional[dict]:
        enc = urllib.parse.quote(ticker)
        crumb_param = f"&crumb={urllib.parse.quote(self._crumb)}" if self._crumb else ""
        for host in ["query1", "query2"]:
            url = (f"https://{host}.finance.yahoo.com/v10/finance/quoteSummary/{enc}"
                   f"?modules={self.MODULES}{crumb_param}")
            data = self._get(url)
            if data:
                result = data.get("quoteSummary", {}).get("result")
                if result:
                    return result[0]
        return None

    # ── Parser ────────────────────────────────────────────────────────

    @staticmethod
    def _raw(d: dict, key: str):
        v = d.get(key)
        return v.get("raw") if isinstance(v, dict) else v

    def _parse(self, ticker: str, r: dict) -> Fundamentals:
        raw = self._raw
        fd  = r.get("financialData", {})
        ks  = r.get("defaultKeyStatistics", {})
        sd  = r.get("summaryDetail", {})
        ap  = r.get("assetProfile", {})
        return Fundamentals(
            ticker              = ticker,
            name                = ap.get("longName") or ap.get("shortName") or ticker,
            sector              = ap.get("sector", ""),
            industry            = ap.get("industry", ""),
            market_cap          = raw(ks, "marketCap") or raw(sd, "marketCap"),
            revenue_growth_yoy  = raw(fd, "revenueGrowth"),
            earnings_growth_yoy = raw(fd, "earningsGrowth"),
            earnings_growth_qoq = raw(ks, "earningsQuarterlyGrowth"),
            gross_margin        = raw(fd, "grossMargins"),
            operating_margin    = raw(fd, "operatingMargins"),
            net_margin          = raw(fd, "profitMargins"),
            roe                 = raw(fd, "returnOnEquity"),
            roa                 = raw(fd, "returnOnAssets"),
            trailing_pe         = raw(sd, "trailingPE"),
            forward_pe          = raw(sd, "forwardPE"),
            peg_ratio           = raw(ks, "pegRatio"),
            price_to_book       = raw(ks, "priceToBook"),
            price_to_sales      = raw(ks, "priceToSalesTrailing12Months"),
            ev_to_ebitda        = raw(ks, "enterpriseToEbitda"),
            dividend_yield      = raw(sd, "dividendYield"),
            free_cash_flow      = raw(fd, "freeCashflow"),
            current_ratio       = raw(fd, "currentRatio"),
            debt_to_equity      = raw(fd, "debtToEquity"),
            beta                = raw(sd, "beta"),
            data_source         = "yahoo_finance",
            fetched_at          = datetime.utcnow().isoformat(),
        )

    # ── Public API ────────────────────────────────────────────────────

    def fetch(self, ticker: str) -> Optional[Fundamentals]:
        r = self._fetch_quote_summary(ticker)
        if r:
            return self._parse(ticker, r)
        progress(f"  ✗  {ticker}: Yahoo quoteSummary failed", "")
        return None

    def fetch_batch(self, tickers: list, delay: float = 1.5) -> list:
        """1.5s inter-request delay stays well within Yahoo's soft rate limit."""
        if not self._session_ok:
            ok = self._init_session()
            if not ok:
                print("\n  ⚠  Yahoo Finance session could not be established.")
                print("     Switching to SEC EDGAR source automatically.\n")
                return SECEdgarSource().fetch_batch(tickers)

        results = []
        for i, ticker in enumerate(tickers):
            progress(f"[{i+1}/{len(tickers)}] {ticker}", "↓")
            f = self.fetch(ticker)
            if f:
                results.append(f)
            time.sleep(delay)
        return results
# ─────────────────────────────────────────────────────────────────────
# Data Source 3 — IBKR Gateway (native ibapi)
# ─────────────────────────────────────────────────────────────────────

class _IBKRApp:
    """
    Minimal EWrapper + EClient mix-in built dynamically so that importing
    this module never fails even when ibapi is not installed.
    Instantiated once per session by IBKRSource.connect().
    """

    def __new__(cls):
        try:
            from ibapi.client  import EClient
            from ibapi.wrapper import EWrapper

            class _App(EWrapper, EClient):
                def __init__(self):
                    EWrapper.__init__(self)
                    EClient.__init__(self, wrapper=self)
                    self.connected      = False
                    self.next_order_id  = 0
                    self._req_counter   = 1000
                    self.pending: dict  = {}   # req_id -> XML string (or "" on error)
                    self.mkt_data: dict = {}   # req_id -> {tick_type: value}
                    self.contract_details: dict = {}  # req_id -> ContractDetails

                # ── EWrapper callbacks ──────────────────────────────

                def nextValidId(self, orderId: int):
                    self.next_order_id = orderId
                    self.connected     = True

                def fundamentalData(self, reqId: int, data: str):
                    self.pending[reqId] = data

                def tickPrice(self, reqId, tickType, price, attrib):
                    if reqId in self.mkt_data and price > 0:
                        self.mkt_data[reqId][tickType] = price

                def tickSize(self, reqId, tickType, size):
                    if reqId in self.mkt_data:
                        self.mkt_data[reqId][tickType] = int(size)

                def tickGeneric(self, reqId, tickType, value):
                    if reqId in self.mkt_data:
                        self.mkt_data[reqId][tickType] = value

                def tickString(self, reqId, tickType, value):
                    # tickType 47 = fundamental ratios (semicolon-delimited key=value)
                    # tickType 48 = dividends string
                    if reqId in self.mkt_data:
                        self.mkt_data[reqId][tickType] = value


                def tickSnapshotEnd(self, reqId: int):
                    pass   # polling handles completion

                def contractDetails(self, reqId: int, contractDetails):
                    self.contract_details[reqId] = contractDetails

                def contractDetailsEnd(self, reqId: int):
                    # If nothing was stored, mark as empty so waiter unblocks
                    if reqId not in self.contract_details:
                        self.contract_details[reqId] = False


                def error(self, reqId, errorTime_or_code, errorCode_or_str,
                          errorString_or_adv="", advancedOrderRejectJson=""):
                    # ibapi 9.81+ inserted errorTime as 2nd positional arg.
                    # Detect by checking if 3rd arg looks like a string message.
                    if isinstance(errorCode_or_str, str):
                        # Old 4-arg signature: error(reqId, errorCode, errorString, adv)
                        errorCode   = errorTime_or_code
                        errorString = errorCode_or_str
                    else:
                        # New 5-arg signature: error(reqId, errorTime, errorCode, errorString, adv)
                        errorCode   = errorCode_or_str
                        errorString = errorString_or_adv

                    # Info-only / connection status codes
                    INFO_CODES = {2104, 2106, 2107, 2108, 2158, 2119, 2176}
                    if errorCode not in INFO_CODES:
                        progress(f"IBKR [{reqId}] {errorCode}: {errorString}", "!")
                    # Unblock any waiter for this request
                    if reqId in self.pending:
                        self.pending[reqId] = ""

                def next_req_id(self) -> int:
                    self._req_counter += 1
                    return self._req_counter

            return _App()

        except ImportError:
            raise RuntimeError(
                "ibapi is not installed.\n"
                "Install:  pip install ibapi\n"
                "Or download from https://interactivebrokers.github.io/ "
                "and run: cd IBJts/source/pythonclient && pip install ."
            )


class IBKRSource:
    """
    Fetches fundamentals from IBKR Gateway using the official ibapi
    Python client — no ib_insync, no third-party libraries.

    ── IB Gateway vs TWS ───────────────────────────────────────────────
    IB Gateway is the headless version: lighter, no GUI, ideal for algos.
    It exposes the same native socket API as TWS on:
      port 4001  live account
      port 4002  paper trading account   <- recommended for testing

    TWS also works — use port 7496 (live) or 7497 (paper).

    ── One-time setup ──────────────────────────────────────────────────
    1. Install ibapi:
         pip install ibapi

    2. Download + install IB Gateway:
         https://www.interactivebrokers.com/en/trading/ibgateway-stable.php

    3. In IB Gateway:  Configure -> Settings -> API -> Settings
         Enable Socket Clients  = ON
         Socket port            = 4002  (paper)
         Read-Only API          = ON
         Allow connections from = 127.0.0.1

    4. Run:
         python screener.py --source ibkr --ibkr-port 4002 --mode both

    ── Data provided ───────────────────────────────────────────────────
    reqFundamentalData("ReportsFinSummary"):
      Reuters pre-computed ratios — P/E, P/B, EV/EBITDA, margins,
      ROE, ROA, growth rates, dividend yield, beta, FCF, debt ratios.
      Same data visible in the TWS fundamentals tab.

    reqMktData(snapshot=True):
      Live/delayed price for computing any missing ratios.

    ── IBKR pacing rule ────────────────────────────────────────────────
    Max 60 paced requests per 10 minutes per account.
    Default delay = 12s between tickers (= 50/10min, safe margin).
    Use --ibkr-delay to override (e.g. 2 if you have a data subscription).
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 4002,
                 client_id: int = 12, timeout: int = 30):
        self.host      = host
        self.port      = port
        self.client_id = client_id
        self.timeout   = timeout
        self._app: Optional[_IBKRApp] = None

    # ── Connection ────────────────────────────────────────────────────

    def connect(self):
        """
        Connect to IB Gateway / TWS.
        Starts the EClient message loop in a daemon thread so it does not
        block the main thread. Waits for nextValidId to confirm handshake.
        """
        import threading

        self._app = _IBKRApp()   # raises if ibapi not installed
        self._app.connect(self.host, self.port, self.client_id)

        t = threading.Thread(target=self._app.run, daemon=True)
        t.start()

        # Block until connected or timeout
        deadline = time.time() + self.timeout
        while not self._app.connected and time.time() < deadline:
            time.sleep(0.05)

        if not self._app.connected:
            self._app.disconnect()
            raise RuntimeError(
                f"Timed out connecting to IB Gateway at {self.host}:{self.port}.\n"
                f"Make sure IB Gateway is running and the API port is {self.port}."
            )

        # Give the gateway a moment to finish handshake before sending requests.
        # Without this, fast machines hit error 504 on the first reqFundamentalData.
        time.sleep(1.5)

        progress(
            f"Connected to IB Gateway {self.host}:{self.port} "
            f"(nextOrderId={self._app.next_order_id})",
            "OK"
        )

    def disconnect(self):
        if self._app:
            self._app.disconnect()
            self._app = None

    # ── Contract details (sector, name, conid) ──────────────────────

    def _resolve_contract(self, ticker: str):
        """
        Use reqContractDetails to get the fully-qualified contract.
        Returns (contract, longName, sector, industry) or None on failure.
        Needed because some tickers require primaryExch to route correctly.
        """
        from ibapi.contract import Contract

        app      = self._app
        req_id   = app.next_req_id()
        app.contract_details[req_id] = None

        stub          = Contract()
        stub.symbol   = ticker
        stub.secType  = "STK"
        stub.currency = "USD"
        stub.exchange = "SMART"

        app.reqContractDetails(req_id, stub)

        deadline = time.time() + self.timeout
        while app.contract_details.get(req_id) is None and time.time() < deadline:
            time.sleep(0.05)

        details = app.contract_details.pop(req_id, None)
        if not details:
            return None, ticker, "", ""

        contract = details.contract
        name     = details.longName or ticker
        sector   = getattr(details, 'industry', '') or ''
        industry = getattr(details, 'subcategory', '') or ''
        return contract, name, sector, industry

    # ── Fetch one ticker ─────────────────────────────────────────────
    #
    # Strategy: reqFundamentalData requires the Reuters subscription (error 10358
    # without it). Instead we use reqMktData with generic tick string "258"
    # (Fundamental Ratios) which delivers ~30 key ratios via tick type 47
    # and works with any standard Level 1 market data subscription.
    #
    # Generic tick 258 delivers tickGeneric callbacks with these field IDs:
    #   47   = P/E ratio
    #   48   = EPS
    #   49   = dividend yield
    #   50   = dividend per share
    #   51   = dividend date (days)
    #   52   = 52-week high
    #   53   = 52-week low
    #   54   = 52-week high date
    #   55   = 52-week low date
    #   56   = put/call ratio
    #   58   = option call open interest
    #   Return on equity, assets, etc. come via tick type 47 encoded values.
    #
    # We also request tick string "456" (IBDividends) for div data and
    # "411" (RT Vol) which carries the last price.
    #
    # For balance-sheet fundamentals (margins, growth, FCF) that are NOT in
    # tick 258, we fall back to reqFundamentalData if available, otherwise
    # we fetch them from SEC EDGAR as a complement (best-of-both approach).

    def fetch(self, ticker: str) -> Optional[Fundamentals]:
        from ibapi.contract import Contract

        app = self._app

        # Step 1: resolve full contract (gets name + sector too)
        contract, name, sector, industry = self._resolve_contract(ticker)
        if contract is None:
            # Fall back to a bare contract if resolution failed
            contract          = Contract()
            contract.symbol   = ticker
            contract.secType  = "STK"
            contract.exchange = "SMART"
            contract.currency = "USD"

        # Step 2: request market data with fundamental ratio ticks (generic tick 258)
        mkt_id = app.next_req_id()
        app.mkt_data[mkt_id] = {}

        app.reqMktData(
            mkt_id,
            contract,
            "258,456,411,104,105,106",  # fundamentals, dividends, rtVol, hist vol
            False,          # snapshot=False so ticks stream in
            False,          # regulatorySnapshot
            []
        )

        # Wait up to 10s collecting ticks
        tick_deadline = time.time() + 10
        while time.time() < tick_deadline:
            snap = app.mkt_data.get(mkt_id, {})
            # Stop early once we have price + P/E (enough for screening)
            has_price = snap.get(4) or snap.get(9)
            has_ratios = snap.get(47) is not None   # tick 47 = fundamental ratios block
            if has_price and has_ratios:
                break
            time.sleep(0.2)

        app.cancelMktData(mkt_id)
        snap = app.mkt_data.pop(mkt_id, {})

        # Step 3: try reqFundamentalData for income-statement metrics
        # (works if Reuters subscription present; gracefully ignored if not)
        xml_str   = ""
        xml_req   = app.next_req_id()
        app.pending[xml_req] = None
        try:
            app.reqFundamentalData(xml_req, contract, "ReportsFinSummary", [])
            xml_deadline = time.time() + 8
            while app.pending.get(xml_req) is None and time.time() < xml_deadline:
                time.sleep(0.1)
            xml_str = app.pending.pop(xml_req, "") or ""
        except Exception:
            app.pending.pop(xml_req, None)

        return self._build_fundamentals(ticker, name, sector, industry, snap, xml_str)

    # ── Build Fundamentals from tick data + optional XML ─────────────

    def _build_fundamentals(self, ticker: str, name: str, sector: str,
                            industry: str, snap: dict,
                            xml_str: str) -> Optional[Fundamentals]:
        """
        Combine market data ticks (always available) with Reuters XML
        (available only with subscription) to build a Fundamentals object.

        Tick IDs used from snap dict:
          4   = last price
          9   = close price
          6   = day high
          7   = day low
          14  = open price
          21  = avg volume
          22  = option call open interest
          29  = call open interest
          30  = put open interest
          31  = call volume
          32  = put volume
          37  = mark price
          47  = fundamental ratios (encoded string, see below)
          49  = dividend yield (raw decimal)
          50  = dividend per share
          58  = option call open interest
          72  = futures open interest
          87  = short-term volume (3 min)
          88  = bid exchange
          89  = ask exchange

        Tick 47 "fundamental ratios" is a semicolon-separated key=value string:
          e.g. "MKTCAP=2927.78;TTMEPSXCLX=6.57;AEPSNORM=7.23;..."
          Full key list documented in IBKR API Reference "Fundamental Ratios"
        """
        # ── Parse tick 47 fundamental ratios string ───────────────────
        ratios: dict = {}
        tick47 = snap.get(47)
        if isinstance(tick47, str) and tick47:
            for pair in tick47.split(";"):
                if "=" in pair:
                    k, _, v = pair.partition("=")
                    try:
                        ratios[k.strip()] = float(v.strip())
                    except ValueError:
                        pass

        # ── Parse Reuters XML if available ───────────────────────────
        xml_ratios: dict = {}
        if xml_str:
            try:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(xml_str)
                for el in root.iter("Ratio"):
                    code = el.get("FieldName") or el.get("Code")
                    if not code:
                        continue
                    val_el = el.find("Value")
                    raw    = (val_el.text if val_el is not None else el.text) or ""
                    try:
                        xml_ratios[code] = float(raw.strip())
                    except ValueError:
                        pass
                for el in root.iter("FundamentalRatios"):
                    for attr, val in el.attrib.items():
                        try:
                            xml_ratios.setdefault(attr, float(val))
                        except (ValueError, TypeError):
                            pass
                # Company name from XML (more reliable than contract details)
                for el in root.iter("Company"):
                    name   = el.get("longName") or el.get("CompanyName") or name
                    sector = el.get("Sector") or sector
            except Exception:
                pass

        def r(key: str) -> Optional[float]:
            return ratios.get(key) or xml_ratios.get(key)

        def pct(key: str) -> Optional[float]:
            v = r(key)
            return v / 100.0 if v is not None else None

        def growth(key: str) -> Optional[float]:
            v = r(key)
            if v is None:
                return None
            return v / 100.0 if abs(v) > 2 else v

        def yield_f(key: str) -> Optional[float]:
            v = r(key)
            if v is None:
                return None
            return v / 100.0 if v > 1 else v

        # ── Price from ticks ─────────────────────────────────────────
        price = snap.get(4) or snap.get(9) or snap.get(37)

        # ── Market cap: tick 47 MKTCAP is in billions ────────────────
        mktcap_b = r("MKTCAP")
        mkt_cap  = mktcap_b * 1e9 if mktcap_b else None

        # ── FCF: XML TTMFCF in millions, tick47 in millions too ───────
        fcf_m = r("TTMFCF")
        fcf   = fcf_m * 1e6 if fcf_m else None

        # ── Dividend yield: prefer tick 49 (decimal), then YIELD field ──
        div_yield = snap.get(49)   # tick 49 = dividend yield, already decimal
        if div_yield is None:
            div_yield = yield_f("YIELD")

        # ── EPS-based P/E if not directly available ───────────────────
        pe = r("PEEXCLXOR") or r("PERATIO")
        if pe is None and price:
            eps = r("TTMEPSXCLX") or r("EPSTTM")
            if eps and eps > 0:
                pe = price / eps

        # ── P/B ───────────────────────────────────────────────────────
        pb = r("PRICE2BK") or r("PBVPS")
        if pb is None and price:
            bvps = r("BVPS")
            if bvps and bvps > 0:
                pb = price / bvps

        # Sanity checks
        if pe  and (pe  <= 0 or pe  > 999): pe  = None
        if pb  and (pb  <= 0 or pb  > 500): pb  = None
        if div_yield and div_yield > 0.30:  div_yield = None

        has_data = any([pe, pb, r("TTMGROSSPCT"), r("AREVCHG"), mkt_cap, price])
        if not has_data:
            progress(f"  ✗  {ticker}: no market data received (market closed or no subscription)", "")
            return None

        return Fundamentals(
            ticker              = ticker,
            name                = name,
            sector              = sector,
            industry            = industry,
            market_cap          = mkt_cap,
            revenue_growth_yoy  = growth("AREVCHG") or growth("TTMREVCHG"),
            earnings_growth_yoy = growth("AEPSCHG"),
            gross_margin        = pct("TTMGROSSPCT"),
            operating_margin    = pct("TTMOPMGN"),
            net_margin          = pct("TTMNPMGN"),
            roe                 = pct("TTMROEPCT"),
            roa                 = pct("TTMROAPCT"),
            trailing_pe         = pe,
            forward_pe          = None,
            peg_ratio           = None,
            price_to_book       = pb,
            price_to_sales      = r("TTMPR2REV"),
            ev_to_ebitda        = r("EV2EBITDA"),
            dividend_yield      = div_yield,
            free_cash_flow      = fcf,
            current_ratio       = r("QCURRATIO"),
            debt_to_equity      = r("QTOTD2EQ"),
            beta                = r("BETA") or r("BETA5Y"),
            data_source         = "ibkr_gateway" + ("+reuters" if xml_ratios else "+mktdata"),
            fetched_at          = datetime.utcnow().isoformat(),
        )

    # ── Batch ─────────────────────────────────────────────────────────

    def fetch_batch(self, tickers: list, delay: float = 12.0) -> list:
        """
        12s default = 5 req/min = 50/10min (IBKR limit is 60/10min).
        If you have a Reuters/Refinitiv data subscription, use --ibkr-delay 2.
        """
        results = []
        for i, ticker in enumerate(tickers):
            progress(f"[{i+1}/{len(tickers)}] {ticker}", "↓")
            try:
                f = self.fetch(ticker)
                if f:
                    results.append(f)
            except Exception as e:
                progress(f"  ✗  {ticker}: {e}", "")
            if i < len(tickers) - 1:
                time.sleep(delay)
        return results

# Scoring — Claude AI
# ─────────────────────────────────────────────

GROWTH_CRITERIA = """
GROWTH STOCK SCORING CRITERIA (score 0-100):

Score HIGH for:
  - Revenue growth YoY > 15%  (+20 pts)
  - EPS/Earnings growth YoY > 20% (+20 pts)
  - Gross margin > 40%  (+15 pts)
  - Operating margin > 15%  (+10 pts)
  - ROE > 20%  (+15 pts)
  - Positive and growing FCF  (+10 pts)
  - PEG ratio < 2 (growth at reasonable price)  (+10 pts)

Score LOWER for:
  - Revenue growth < 5%  (-15 pts)
  - Negative earnings growth  (-20 pts)
  - Gross margin < 20%  (-15 pts)
  - D/E ratio > 200 (unless tech/high-growth sector)  (-10 pts)
  - Trailing P/E > 100 without exceptional growth  (-10 pts)
  - Negative FCF with low growth  (-15 pts)
"""

VALUE_CRITERIA = """
VALUE STOCK SCORING CRITERIA (score 0-100):

Score HIGH for:
  - Trailing P/E < 15  (+20 pts)
  - Forward P/E < 12  (+15 pts)
  - P/B < 2  (+15 pts)
  - EV/EBITDA < 10  (+15 pts)
  - Positive and strong FCF  (+15 pts)
  - Dividend yield > 2%  (+10 pts)
  - Low debt (D/E < 50)  (+10 pts)

Score LOWER for:
  - Trailing P/E > 30  (-15 pts)
  - P/B > 5  (-10 pts)
  - Negative FCF  (-20 pts)
  - Dividend cut or no dividend (for value context)  (-5 pts)
  - Very high debt (D/E > 150)  (-15 pts)
  - Declining revenues  (-10 pts)
"""


def _build_screening_prompt(fundamentals: list, mode: str, top_n: int, sector_filter: str) -> str:
    stocks_json = json.dumps([f.to_dict() for f in fundamentals], indent=2)

    criteria = ""
    if mode in ("growth", "both"):
        criteria += GROWTH_CRITERIA
    if mode in ("value", "both"):
        criteria += VALUE_CRITERIA

    mode_instruction = {
        "growth": f"Select and rank the TOP {top_n} GROWTH stocks.",
        "value":  f"Select and rank the TOP {top_n} VALUE stocks.",
        "both":   f"Select and rank the TOP {top_n} GROWTH stocks AND TOP {top_n} VALUE stocks.",
    }[mode]

    sector_note = f"Sector filter applied: {sector_filter}. Prefer stocks in this sector but include others if they strongly qualify." \
        if sector_filter != "all" else "No sector filter — consider all sectors."

    return f"""You are a senior quantitative equity analyst with 20 years of experience.

{criteria}

{mode_instruction}
{sector_note}

Stock fundamentals to analyse:
{stocks_json}

Return ONLY valid JSON — no markdown fences, no explanation, no preamble.
Use ONLY tickers present in the input data.
Scores must be integers 1-100.
Rationale must be 2-3 sentences specific to the actual numbers.

Required JSON structure:
{{
  "growth": [
    {{
      "ticker": "AAPL",
      "name": "Apple Inc",
      "sector": "Technology",
      "score": 88,
      "rationale": "Revenue grew 22% YoY driven by services expansion, while operating margins expanded to 31%, well above sector average. ROE of 147% reflects highly efficient capital deployment. PEG of 1.8 indicates growth at a reasonable price.",
      "highlights": {{
        "revenue_growth": "22.0%",
        "earnings_growth": "18.5%",
        "gross_margin": "43.2%",
        "roe": "147%",
        "forward_pe": "27x",
        "peg": "1.8"
      }}
    }}
  ],
  "value": [
    {{
      "ticker": "JPM",
      "name": "JPMorgan Chase",
      "sector": "Financials",
      "score": 84,
      "rationale": "Trading at 11x trailing earnings with a P/B of 1.6x, well below the banking sector average. Dividend yield of 2.8% with 15 consecutive years of dividend growth provides income floor. FCF strongly positive at $28B.",
      "highlights": {{
        "trailing_pe": "11x",
        "price_to_book": "1.6x",
        "dividend_yield": "2.8%",
        "ev_ebitda": "8x",
        "debt_to_equity": "45",
        "fcf": "$28B"
      }}
    }}
  ]
}}

Include all requested categories. If mode is "growth", include only "growth" key. If "value", only "value". If "both", include both.
"""


def score_with_claude(fundamentals: list, mode: str, top_n: int,
                      sector_filter: str = "all") -> dict:
    """Send fundamentals to Claude for scoring. Returns dict with growth/value lists."""
    if not ANTHROPIC_API_KEY:
        raise RuntimeError(
            "ANTHROPIC_API_KEY environment variable is not set.\n"
            "Export it:  export ANTHROPIC_API_KEY='sk-ant-...'\n"
            "Or run with --demo flag to use rule-based scoring."
        )

    prompt = _build_screening_prompt(fundamentals, mode, top_n, sector_filter)

    progress("Sending to Claude AI for scoring...", "🤖")
    payload = {
        "model":      ANTHROPIC_MODEL,
        "max_tokens": 4096,
        "messages":   [{"role": "user", "content": prompt}],
    }
    resp = _post_json(
        "api.anthropic.com",
        "/v1/messages",
        payload,
        headers={
            "x-api-key":         ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
        },
        timeout=90,
    )

    raw = ""
    for block in resp.get("content", []):
        if block.get("type") == "text":
            raw += block["text"]

    # Strip markdown fences if present
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.rstrip("`").strip()

    return json.loads(raw)


# ─────────────────────────────────────────────
# Rule-based fallback scorer (no API key needed)
# ─────────────────────────────────────────────

def score_rule_based(fundamentals: list, mode: str, top_n: int) -> dict:
    """Simple rule-based scoring when Anthropic API is not available."""

    def growth_score(f: Fundamentals) -> float:
        s = 50.0
        if f.revenue_growth_yoy is not None:
            s += min(20, f.revenue_growth_yoy * 100) if f.revenue_growth_yoy > 0 else max(-15, f.revenue_growth_yoy * 80)
        if f.earnings_growth_yoy is not None:
            s += min(20, f.earnings_growth_yoy * 80) if f.earnings_growth_yoy > 0 else -20
        if f.gross_margin is not None:
            s += (f.gross_margin - 0.30) * 60
        if f.operating_margin is not None:
            s += (f.operating_margin - 0.10) * 40
        if f.roe is not None:
            s += min(15, f.roe * 30) if f.roe > 0 else -10
        if f.debt_to_equity and f.debt_to_equity > 200:
            s -= 10
        if f.peg_ratio and 0 < f.peg_ratio < 2:
            s += 10
        return max(1, min(99, round(s)))

    def value_score(f: Fundamentals) -> float:
        s = 50.0
        if f.trailing_pe is not None and f.trailing_pe > 0:
            if f.trailing_pe < 15:   s += 20
            elif f.trailing_pe < 20: s += 10
            elif f.trailing_pe > 30: s -= 15
        if f.price_to_book is not None and f.price_to_book > 0:
            if f.price_to_book < 2:  s += 15
            elif f.price_to_book < 3: s += 5
            elif f.price_to_book > 5: s -= 10
        if f.ev_to_ebitda is not None and f.ev_to_ebitda > 0:
            if f.ev_to_ebitda < 10:  s += 15
            elif f.ev_to_ebitda < 15: s += 5
        if f.dividend_yield and f.dividend_yield > 0.02: s += 10
        if f.free_cash_flow:
            s += 15 if f.free_cash_flow > 0 else -20
        if f.debt_to_equity is not None:
            if f.debt_to_equity < 50:  s += 10
            elif f.debt_to_equity > 150: s -= 15
        return max(1, min(99, round(s)))

    def fmt_pct(v):
        return f"{v*100:.1f}%" if v is not None else "N/A"
    def fmt_x(v):
        return f"{v:.1f}x" if v is not None else "N/A"

    def make_entry(f, score, stype):
        if stype == "growth":
            hl = {
                "revenue_growth":   fmt_pct(f.revenue_growth_yoy),
                "earnings_growth":  fmt_pct(f.earnings_growth_yoy),
                "gross_margin":     fmt_pct(f.gross_margin),
                "operating_margin": fmt_pct(f.operating_margin),
                "roe":              fmt_pct(f.roe),
                "forward_pe":       fmt_x(f.forward_pe),
            }
            rg = fmt_pct(f.revenue_growth_yoy)
            gm = fmt_pct(f.gross_margin)
            rationale = (
                f"Revenue growth of {rg} and gross margin of {gm} indicate strong "
                f"operational momentum. Rule-based score — run with ANTHROPIC_API_KEY for AI analysis."
            )
        else:
            hl = {
                "trailing_pe":    fmt_x(f.trailing_pe),
                "price_to_book":  fmt_x(f.price_to_book),
                "ev_ebitda":      fmt_x(f.ev_to_ebitda),
                "dividend_yield": fmt_pct(f.dividend_yield),
                "debt_to_equity": str(round(f.debt_to_equity, 1)) if f.debt_to_equity is not None else "N/A",
                "fcf":            f"${f.free_cash_flow/1e9:.1f}B" if f.free_cash_flow else "N/A",
            }
            pe = fmt_x(f.trailing_pe)
            pb = fmt_x(f.price_to_book)
            rationale = (
                f"Trades at {pe} P/E and {pb} P/B, suggesting potential undervaluation. "
                "Rule-based score — run with ANTHROPIC_API_KEY for AI-powered analysis."
            )
        return {
            "ticker": f.ticker, "name": f.name, "sector": f.sector,
            "score": score, "rationale": rationale, "highlights": hl,
        }

    result = {}
    if mode in ("growth", "both"):
        ranked = sorted(fundamentals, key=lambda f: growth_score(f), reverse=True)[:top_n]
        result["growth"] = [make_entry(f, growth_score(f), "growth") for f in ranked]
    if mode in ("value", "both"):
        ranked = sorted(fundamentals, key=lambda f: value_score(f), reverse=True)[:top_n]
        result["value"] = [make_entry(f, value_score(f), "value") for f in ranked]
    return result


# ─────────────────────────────────────────────
# Output formatters
# ─────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
GREEN  = "\033[32m"
BLUE   = "\033[34m"
YELLOW = "\033[33m"
CYAN   = "\033[36m"
DIM    = "\033[2m"

BAR_WIDTH = 30


def _score_bar(score: int, color: str) -> str:
    filled = round(score / 100 * BAR_WIDTH)
    bar = "█" * filled + "░" * (BAR_WIDTH - filled)
    return f"{color}{bar}{RESET} {BOLD}{score:>3}/100{RESET}"


def print_results(results: dict, mode: str):
    categories = []
    if mode in ("growth", "both") and "growth" in results:
        categories.append(("growth", results["growth"], GREEN, "↑ Growth stocks"))
    if mode in ("value", "both") and "value" in results:
        categories.append(("value", results["value"], BLUE, "$ Value stocks"))

    for stype, stocks, color, label in categories:
        header(f"{label}  —  Top {len(stocks)} picks")
        for i, s in enumerate(stocks, 1):
            score = s.get("score", 0)
            print(f"\n  {BOLD}#{i}  {color}{s['ticker']}{RESET}  {s.get('name','')}")
            if s.get("sector"):
                print(f"      {DIM}{s['sector']}{RESET}")
            print(f"      Score  {_score_bar(score, color)}")
            print()

            # Highlights table
            hl = s.get("highlights", {})
            if hl:
                col_w = 22
                items = list(hl.items())
                for j in range(0, len(items), 2):
                    row = items[j:j+2]
                    line = "      "
                    for k, v in row:
                        label_str = k.replace("_", " ").title()
                        line += f"{DIM}{label_str:<{col_w}}{RESET}{BOLD}{v:<18}{RESET}"
                    print(line)
            print()

            # Rationale
            rationale = s.get("rationale", "")
            if rationale:
                # word-wrap at 65 chars
                words = rationale.split()
                lines, line = [], []
                for word in words:
                    if sum(len(w)+1 for w in line) + len(word) > 65:
                        lines.append(" ".join(line))
                        line = [word]
                    else:
                        line.append(word)
                if line:
                    lines.append(" ".join(line))
                print(f"      {CYAN}Analysis:{RESET}")
                for l in lines:
                    print(f"        {l}")
            print("  " + "─" * 66)


def save_csv(results: dict, path: str):
    rows = []
    for stype, stocks in results.items():
        for rank, s in enumerate(stocks, 1):
            row = {"strategy": stype, "rank": rank,
                   "ticker": s["ticker"], "name": s.get("name",""),
                   "sector": s.get("sector",""), "score": s.get("score","")}
            row.update(s.get("highlights", {}))
            row["rationale"] = s.get("rationale","")
            rows.append(row)
    if not rows:
        return
    keys = list(rows[0].keys())
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n  ✓  Results saved to {path}")


def save_json(results: dict, path: str):
    with open(path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"  ✓  Full results saved to {path}")


# ─────────────────────────────────────────────
# Demo mode — built-in sample data
# ─────────────────────────────────────────────

DEMO_DATA = [
    Fundamentals("NVDA","NVIDIA Corporation","Technology","Semiconductors",
        market_cap=2.2e12, revenue_growth_yoy=1.22, earnings_growth_yoy=2.68,
        gross_margin=0.747, operating_margin=0.613, net_margin=0.558,
        roe=1.239, roa=0.449, trailing_pe=65.2, forward_pe=32.1, peg_ratio=0.9,
        price_to_book=35.2, price_to_sales=28.1, ev_to_ebitda=52.3,
        free_cash_flow=27e9, debt_to_equity=41.1, beta=1.68, dividend_yield=0.003),
    Fundamentals("MSFT","Microsoft Corporation","Technology","Software",
        market_cap=3.1e12, revenue_growth_yoy=0.158, earnings_growth_yoy=0.212,
        gross_margin=0.698, operating_margin=0.445, net_margin=0.358,
        roe=0.392, roa=0.189, trailing_pe=35.8, forward_pe=29.4, peg_ratio=2.1,
        price_to_book=13.4, price_to_sales=12.8, ev_to_ebitda=26.4,
        free_cash_flow=75e9, debt_to_equity=38.2, beta=0.89, dividend_yield=0.007),
    Fundamentals("META","Meta Platforms","Technology","Social Media",
        market_cap=1.25e12, revenue_growth_yoy=0.245, earnings_growth_yoy=0.713,
        gross_margin=0.812, operating_margin=0.412, net_margin=0.352,
        roe=0.366, roa=0.198, trailing_pe=24.1, forward_pe=20.8, peg_ratio=1.1,
        price_to_book=8.7, price_to_sales=8.5, ev_to_ebitda=16.2,
        free_cash_flow=52e9, debt_to_equity=19.8, beta=1.21, dividend_yield=0.004),
    Fundamentals("AMZN","Amazon.com Inc","Consumer Cyclical","E-Commerce",
        market_cap=1.9e12, revenue_growth_yoy=0.121, earnings_growth_yoy=2.34,
        gross_margin=0.474, operating_margin=0.107, net_margin=0.079,
        roe=0.228, roa=0.071, trailing_pe=38.2, forward_pe=31.6, peg_ratio=1.4,
        price_to_book=8.9, price_to_sales=2.9, ev_to_ebitda=19.7,
        free_cash_flow=38e9, debt_to_equity=57.4, beta=1.14, dividend_yield=None),
    Fundamentals("JPM","JPMorgan Chase","Financials","Major Banks",
        market_cap=585e9, revenue_growth_yoy=0.091, earnings_growth_yoy=0.152,
        gross_margin=0.512, operating_margin=0.338, net_margin=0.274,
        roe=0.168, roa=0.013, trailing_pe=12.4, forward_pe=11.8, peg_ratio=1.8,
        price_to_book=2.1, price_to_sales=3.8, ev_to_ebitda=9.4,
        free_cash_flow=28e9, debt_to_equity=123.4, beta=1.07, dividend_yield=0.024),
    Fundamentals("BRK-B","Berkshire Hathaway B","Financials","Insurance",
        market_cap=892e9, revenue_growth_yoy=0.042, earnings_growth_yoy=-0.08,
        gross_margin=0.298, operating_margin=0.128, net_margin=0.143,
        roe=0.094, roa=0.046, trailing_pe=9.2, forward_pe=8.8, peg_ratio=None,
        price_to_book=1.6, price_to_sales=2.1, ev_to_ebitda=7.8,
        free_cash_flow=41e9, debt_to_equity=26.7, beta=0.88, dividend_yield=None),
    Fundamentals("XOM","ExxonMobil","Energy","Oil & Gas Integrated",
        market_cap=498e9, revenue_growth_yoy=-0.038, earnings_growth_yoy=-0.245,
        gross_margin=0.371, operating_margin=0.142, net_margin=0.101,
        roe=0.128, roa=0.072, trailing_pe=13.8, forward_pe=12.1, peg_ratio=None,
        price_to_book=1.9, price_to_sales=1.4, ev_to_ebitda=8.2,
        free_cash_flow=18e9, debt_to_equity=18.3, beta=0.68, dividend_yield=0.034),
    Fundamentals("JNJ","Johnson & Johnson","Healthcare","Drug Manufacturers",
        market_cap=394e9, revenue_growth_yoy=0.062, earnings_growth_yoy=0.098,
        gross_margin=0.682, operating_margin=0.248, net_margin=0.218,
        roe=0.212, roa=0.098, trailing_pe=15.2, forward_pe=13.9, peg_ratio=2.3,
        price_to_book=5.8, price_to_sales=3.9, ev_to_ebitda=11.4,
        free_cash_flow=19e9, debt_to_equity=41.2, beta=0.61, dividend_yield=0.031),
    Fundamentals("LLY","Eli Lilly","Healthcare","Drug Manufacturers",
        market_cap=742e9, revenue_growth_yoy=0.364, earnings_growth_yoy=0.852,
        gross_margin=0.791, operating_margin=0.328, net_margin=0.276,
        roe=1.842, roa=0.228, trailing_pe=62.4, forward_pe=31.2, peg_ratio=1.2,
        price_to_book=52.1, price_to_sales=17.2, ev_to_ebitda=41.8,
        free_cash_flow=7e9, debt_to_equity=187.4, beta=0.42, dividend_yield=0.006),
    Fundamentals("KO","Coca-Cola Company","Consumer Defensive","Beverages",
        market_cap=264e9, revenue_growth_yoy=0.028, earnings_growth_yoy=0.052,
        gross_margin=0.601, operating_margin=0.228, net_margin=0.238,
        roe=0.411, roa=0.082, trailing_pe=22.8, forward_pe=21.4, peg_ratio=3.8,
        price_to_book=11.2, price_to_sales=5.9, ev_to_ebitda=18.4,
        free_cash_flow=9e9, debt_to_equity=163.8, beta=0.56, dividend_yield=0.031),
    Fundamentals("WMT","Walmart Inc","Consumer Defensive","Discount Stores",
        market_cap=648e9, revenue_growth_yoy=0.052, earnings_growth_yoy=0.138,
        gross_margin=0.241, operating_margin=0.043, net_margin=0.025,
        roe=0.218, roa=0.071, trailing_pe=38.1, forward_pe=31.4, peg_ratio=4.2,
        price_to_book=7.8, price_to_sales=0.97, ev_to_ebitda=16.2,
        free_cash_flow=12e9, debt_to_equity=56.4, beta=0.52, dividend_yield=0.011),
    Fundamentals("AVGO","Broadcom Inc","Technology","Semiconductors",
        market_cap=812e9, revenue_growth_yoy=0.441, earnings_growth_yoy=0.112,
        gross_margin=0.688, operating_margin=0.348, net_margin=0.118,
        roe=0.644, roa=0.064, trailing_pe=28.4, forward_pe=22.1, peg_ratio=1.3,
        price_to_book=12.8, price_to_sales=10.4, ev_to_ebitda=22.6,
        free_cash_flow=21e9, debt_to_equity=98.2, beta=1.14, dividend_yield=0.012),
    Fundamentals("V","Visa Inc","Financials","Credit Services",
        market_cap=512e9, revenue_growth_yoy=0.098, earnings_growth_yoy=0.142,
        gross_margin=0.808, operating_margin=0.668, net_margin=0.522,
        roe=0.524, roa=0.188, trailing_pe=28.1, forward_pe=24.6, peg_ratio=2.1,
        price_to_book=15.2, price_to_sales=14.8, ev_to_ebitda=22.1,
        free_cash_flow=22e9, debt_to_equity=52.4, beta=0.94, dividend_yield=0.007),
    Fundamentals("ORCL","Oracle Corporation","Technology","Software",
        market_cap=348e9, revenue_growth_yoy=0.088, earnings_growth_yoy=0.236,
        gross_margin=0.718, operating_margin=0.278, net_margin=0.218,
        roe=None, roa=0.068, trailing_pe=21.4, forward_pe=18.2, peg_ratio=1.8,
        price_to_book=None, price_to_sales=5.8, ev_to_ebitda=17.4,
        free_cash_flow=11e9, debt_to_equity=None, beta=1.12, dividend_yield=0.014),
    Fundamentals("CVX","Chevron Corporation","Energy","Oil & Gas Integrated",
        market_cap=278e9, revenue_growth_yoy=-0.064, earnings_growth_yoy=-0.318,
        gross_margin=0.342, operating_margin=0.118, net_margin=0.082,
        roe=0.094, roa=0.062, trailing_pe=16.2, forward_pe=14.8, peg_ratio=None,
        price_to_book=1.7, price_to_sales=1.4, ev_to_ebitda=7.4,
        free_cash_flow=11e9, debt_to_equity=13.2, beta=0.79, dividend_yield=0.041),
]


# ─────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(
        description="Fundamental Stock Screener — SEC EDGAR + Yahoo Finance + IBKR + Claude AI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Quick demo (no API keys required):
  python screener.py --demo

  # SEC EDGAR (default — official US filings, no auth needed):
  export ANTHROPIC_API_KEY=sk-ant-...
  python screener.py --mode both --universe sp500 --top 10

  # Yahoo Finance source (full ratios incl. P/E, EV/EBITDA — requires stable session):
  python screener.py --mode both --source yahoo --top 10

  # Value stocks, technology sector, save output:
  python screener.py --mode value --sector technology --top 5 --save-csv picks.csv

  # Custom tickers:
  python screener.py --tickers AAPL MSFT NVDA AMZN META --mode both --no-ai

  # IBKR as data source (requires TWS/Gateway running locally):
  python screener.py --source ibkr --ibkr-port 7497 --mode growth --top 10
        """
    )
    p.add_argument("--mode",       choices=["growth","value","both"], default="both",
                   help="Screening strategy (default: both)")
    p.add_argument("--source",     choices=["edgar","yahoo","ibkr"], default="edgar",
                   help="Data source: edgar (SEC, reliable, free), yahoo (richer ratios), ibkr (default: edgar)")
    p.add_argument("--universe",   choices=list(UNIVERSES.keys()), default="sp500",
                   help="Stock universe (default: sp500)")
    p.add_argument("--sector",     default="all",
                   choices=["all","technology","healthcare","financials",
                            "consumer","industrials","energy"],
                   help="Sector filter (default: all)")
    p.add_argument("--top",        type=int, default=10,
                   help="Number of top stocks to return per strategy (default: 10)")
    p.add_argument("--max-fetch",  type=int, default=40,
                   help="Max tickers to fetch data for (default: 40)")
    p.add_argument("--tickers",    nargs="+", metavar="TICKER",
                   help="Custom list of tickers (overrides --universe)")
    p.add_argument("--demo",       action="store_true",
                   help="Run with built-in sample data (no API keys or internet needed)")
    p.add_argument("--no-ai",      action="store_true",
                   help="Use rule-based scoring instead of Claude AI")
    p.add_argument("--save-csv",   metavar="PATH",
                   help="Save results to CSV file")
    p.add_argument("--save-json",  metavar="PATH",
                   help="Save results to JSON file")
    # IBKR options
    p.add_argument("--ibkr-host",      default="127.0.0.1",
                   help="IB Gateway host (default: 127.0.0.1)")
    p.add_argument("--ibkr-port",      type=int, default=4002,
                   help="IB Gateway port: 4002=paper, 4001=live, 7497=TWS paper (default: 4002)")
    p.add_argument("--ibkr-client-id", type=int, default=12,
                   help="API client ID — must be unique per connection (default: 12)")
    p.add_argument("--ibkr-delay",     type=float, default=12.0,
                   help="Seconds between IBKR requests (default: 12 = 5/min, safe under pacing limit)")
    return p.parse_args()


def main():
    args = parse_args()

    print(f"\n{BOLD}{'═'*70}")
    print(f"  FUNDAMENTAL STOCK SCREENER")
    print(f"  Mode: {args.mode.upper()}  |  Source: {args.source.upper()}  |  Top: {args.top}")
    print(f"{'═'*70}{RESET}\n")

    # ── Step 1: Collect fundamentals ──────────────────────────────────

    if args.demo:
        header("Demo mode — using built-in sample data (15 stocks)")
        fundamentals = DEMO_DATA
        progress(f"Loaded {len(fundamentals)} stocks", "✓")
    else:
        if args.tickers:
            tickers = [t.upper() for t in args.tickers]
        else:
            tickers = UNIVERSES[args.universe][: args.max_fetch]

        if args.source == "ibkr":
            header(f"Fetching fundamentals via IB Gateway ({len(tickers)} stocks)")
            print(f"  {DIM}Host: {args.ibkr_host}:{args.ibkr_port}  "
                  f"ClientID: {args.ibkr_client_id}  "
                  f"Delay: {args.ibkr_delay}s/ticker{RESET}\n")
            src = IBKRSource(host=args.ibkr_host, port=args.ibkr_port,
                             client_id=args.ibkr_client_id)
            src.connect()
            try:
                fundamentals = src.fetch_batch(tickers, delay=args.ibkr_delay)
            finally:
                src.disconnect()
        elif args.source == "yahoo":
            header(f"Fetching fundamentals from Yahoo Finance ({len(tickers)} stocks)")
            print(f"  {DIM}Tip: if Yahoo rate-limits you, switch to --source edgar (no auth needed){RESET}\n")
            src = YahooFinanceSource()
            fundamentals = src.fetch_batch(tickers)
        else:
            # Default: SEC EDGAR (most reliable)
            header(f"Fetching fundamentals from SEC EDGAR ({len(tickers)} stocks)")
            print(f"  {DIM}Source: Official US SEC filings  |  No API key required  |  ~0.12s/stock{RESET}\n")
            src = SECEdgarSource()
            fundamentals = src.fetch_batch(tickers)

        progress(f"Successfully fetched data for {len(fundamentals)} stocks", "✓")

    if not fundamentals:
        print(f"\n{YELLOW}No fundamental data could be retrieved.")
        print(f"Try --demo for offline mode, or check your internet connection.{RESET}")
        sys.exit(1)

    # ── Step 2: Score and rank ─────────────────────────────────────────

    header("Scoring & ranking stocks")

    if args.no_ai or not ANTHROPIC_API_KEY:
        if not args.no_ai and not ANTHROPIC_API_KEY:
            print(f"  {YELLOW}⚠  ANTHROPIC_API_KEY not set — using rule-based scoring.{RESET}")
            print(f"  {DIM}   Set it to enable AI scoring: export ANTHROPIC_API_KEY=sk-ant-...{RESET}\n")
        results = score_rule_based(fundamentals, args.mode, args.top)
    else:
        results = score_with_claude(fundamentals, args.mode, args.top, args.sector)

    # ── Step 3: Display ───────────────────────────────────────────────

    print_results(results, args.mode)

    # ── Step 4: Save ──────────────────────────────────────────────────

    if args.save_csv:
        save_csv(results, args.save_csv)
    if args.save_json:
        save_json(results, args.save_json)

    print(f"\n{DIM}  Screener complete — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}{RESET}\n")


if __name__ == "__main__":
    main()