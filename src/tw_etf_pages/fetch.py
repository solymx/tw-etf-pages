"""Download official Excel holdings (with WAF warmup / retries) + zdsetf fallback."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import requests

from .config import AppConfig, EtfConfig
from .utils import today_taipei

logger = logging.getLogger(__name__)

UNI_WARMUP = "https://www.ezmoney.com.tw/"
UNI_EXCEL = "https://www.ezmoney.com.tw/ETF/Fund/AssetExcelNPOI?fundCode={fund_code}"
FH_EXCEL = "https://www.fhtrust.com.tw/api/assetsExcel/{fund_code}/{yyyymmdd}"
ZDSETF_SNAPSHOT = "https://zdsetf.com/api/etfs/{ticker}/snapshot"
YUANTA_RATIO = "https://www.yuantaetfs.com/product/detail/{ticker}/ratio"
CATHAY_CWAPI = "https://cwapi.cathaysite.com.tw"
CATHAY_STOCKS = CATHAY_CWAPI + "/api/ETF/GetETFDetailStockList"
CATHAY_ASSETS = CATHAY_CWAPI + "/api/ETF/GetETFAssets"
CATHAY_REFERER = "https://www.cathaysite.com.tw/"
# cwapi/Akamai blocks non-browser User-Agents (project UA → 403).
CATHAY_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

UOBAM_BASE = "https://www.uobam.com.tw"
UOBAM_PCF_API = UOBAM_BASE + "/json/reply/WebSitePcfRequest"
UOBAM_BROWSER_UA = CATHAY_BROWSER_UA

KGI_BASE = "https://www.kgifund.com.tw"
KGI_FUND_DETAIL = KGI_BASE + "/Fund/Detail?fundID={fund_code}"
KGI_BROWSER_UA = CATHAY_BROWSER_UA

SINOPAC_PCF = "https://sitc.sinopac.com/SinopacEtfs/Etfs/SinglePcf/{ticker}"
SINOPAC_BROWSER_UA = CATHAY_BROWSER_UA

CAPITAL_BASE = "https://www.capitalfund.com.tw"
CAPITAL_BUYBACK = CAPITAL_BASE + "/CFWeb/api/etf/buyback"

# Node extracts FundWeights from Nuxt SSR window.__NUXT__ (packed IIFE; not pure-JSON).
_YUANTA_EXTRACT_JS = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
const m = html.match(/<script>window\.__NUXT__=(.*?)<\/script>/s);
if (!m) { console.error('yuanta: missing window.__NUXT__'); process.exit(2); }
const nuxt = eval(m[1]);
const pages = (nuxt && nuxt.data) || [];
let wd = null;
for (const page of pages) {
  if (page && page.weightData && page.weightData.FundWeights) { wd = page.weightData; break; }
}
if (!wd) { console.error('yuanta: weightData.FundWeights not found'); process.exit(3); }
const pcf = wd.PCF || {};
const fw = wd.FundWeights || {};
const stocks = fw.StockWeights || [];
const futures = fw.FutureWeights || [];
const tr = String(pcf.trandate || '');
const snapshot_date = /^\d{8}$/.test(tr)
  ? tr.replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3')
  : tr;
const out = {
  source_url: process.argv[2] || '',
  ticker: process.argv[3] || String(pcf.markcd || ''),
  snapshot_date,
  fundid: pcf.fundid,
  fundname: pcf.fundname,
  markcd: pcf.markcd,
  upddate: pcf.upddate,
  summary: fw.Summary || null,
  holdings: stocks.map((h) => ({
    stock_code: String(h.code),
    stock_name: h.name,
    shares: h.qty,
    weight_pct: h.weights,
  })),
  futures: futures.map((h) => ({
    code: h.code,
    name: h.name,
    shares: h.qty,
    weight_pct: h.weights,
    ym: h.ym,
  })),
};
process.stdout.write(JSON.stringify(out));
"""



class FetchError(RuntimeError):
    pass


def _session(cfg: AppConfig) -> requests.Session:
    s = requests.Session()
    ua = cfg.fetch.get(
        "user_agent",
        "tw-etf-pages/1.0 (public ETF holdings archive)",
    )
    s.headers.update(
        {
            "User-Agent": ua,
            "Accept": "*/*",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        }
    )
    return s


def _retry_get(
    session: requests.Session,
    url: str,
    *,
    retries: int,
    backoff: float,
    timeout: float,
    **kwargs: Any,
) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = session.get(url, timeout=timeout, **kwargs)
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            logger.warning("GET %s attempt %s/%s failed: %s", url, attempt, retries, exc)
            if attempt < retries:
                time.sleep(backoff * attempt)
    raise FetchError(f"GET failed after {retries} tries: {url}: {last_exc}")


def fetch_uni_excel(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Warm WAF cookie jar, then download Uni AssetExcelNPOI."""
    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)

    logger.info("Uni WAF warmup for %s", etf.ticker)
    warm = _retry_get(session, UNI_WARMUP, retries=retries, backoff=backoff, timeout=timeout)
    if warm.status_code >= 400:
        logger.warning("warmup status %s (continuing)", warm.status_code)

    url = UNI_EXCEL.format(fund_code=etf.fund_code)
    logger.info("Downloading Uni Excel %s → %s", url, dest)
    resp = _retry_get(session, url, retries=retries, backoff=backoff, timeout=timeout)
    if resp.status_code != 200:
        raise FetchError(f"Uni Excel HTTP {resp.status_code} for {etf.ticker}: {url}")
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "html" in ctype and len(resp.content) < 5000:
        raise FetchError(f"Uni Excel looks like HTML challenge for {etf.ticker}")
    if len(resp.content) < 1000:
        raise FetchError(f"Uni Excel too small ({len(resp.content)} bytes) for {etf.ticker}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return dest


def fetch_fh_excel(
    cfg: AppConfig,
    etf: EtfConfig,
    dest: Path,
    as_of: date | None = None,
    lookback_days: int = 7,
) -> Path:
    """Download FH Excel for as_of (default today), walking back if empty."""
    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)

    start = as_of or today_taipei()
    errors: list[str] = []
    for delta in range(lookback_days + 1):
        d = start - timedelta(days=delta)
        ymd = d.strftime("%Y%m%d")
        url = FH_EXCEL.format(fund_code=etf.fund_code, yyyymmdd=ymd)
        logger.info("Trying FH Excel %s", url)
        resp = _retry_get(session, url, retries=retries, backoff=backoff, timeout=timeout)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        body = resp.content
        # empty / 查無資料 JSON
        if "json" in ctype or body[:1] == b"{":
            errors.append(f"{ymd}: no data yet ({body[:80]!r})")
            continue
        if resp.status_code != 200:
            errors.append(f"{ymd}: HTTP {resp.status_code}")
            continue
        if len(body) < 500:
            errors.append(f"{ymd}: too small ({len(body)})")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return dest

    raise FetchError(
        f"FH Excel unavailable for {etf.ticker} in last {lookback_days} days: "
        + "; ".join(errors[-3:])
    )


def fetch_zdsetf_snapshot(cfg: AppConfig, ticker: str, dest: Path) -> Path:
    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    url = ZDSETF_SNAPSHOT.format(ticker=ticker)
    logger.info("zdsetf snapshot %s", url)
    resp = _retry_get(session, url, retries=retries, backoff=backoff, timeout=timeout)
    if resp.status_code != 200:
        raise FetchError(f"zdsetf HTTP {resp.status_code}: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return dest



def fetch_yuanta_ratio(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Download YuantaETFs ratio SSR page and extract FundWeights JSON via Node.

    Official page embeds holdings in window.__NUXT__ (Nuxt 2 packed payload).
    There is no stable public Excel/CSV URL; zdsetf does not track passive 0050.
    Requires Node.js on PATH (preinstalled on GitHub-hosted Ubuntu runners).
    """
    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    url = etf.source_page or YUANTA_RATIO.format(ticker=etf.ticker)
    logger.info("Yuanta ratio page %s", url)
    html = ""
    req_err: Exception | None = None
    try:
        # Single attempt: Yuanta cert chain fails SSL verify on some OpenSSL builds
        # (Missing Subject Key Identifier). Fall back to curl quickly.
        resp = session.get(url, timeout=timeout)
        if resp.status_code != 200:
            raise FetchError(f"Yuanta ratio HTTP {resp.status_code}: {url}")
        html = resp.text
    except Exception as exc:  # noqa: BLE001 — SSL or transport → curl fallback
        req_err = exc
        logger.warning("Yuanta requests GET failed (%s); trying curl", exc)
        try:
            proc = subprocess.run(
                [
                    "curl", "-fsSL", "--max-time", str(int(timeout)),
                    "-A", session.headers.get("User-Agent", "tw-etf-pages/1.0"),
                    url,
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout + 5,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as curl_exc:
            raise FetchError(
                f"Yuanta ratio fetch failed (requests+curl): {req_err}"
            ) from curl_exc
        if proc.returncode != 0:
            raise FetchError(
                f"Yuanta curl failed rc={proc.returncode}: {proc.stderr[:300]!r} "
                f"(requests: {req_err})"
            ) from req_err
        html = proc.stdout
    if "window.__NUXT__" not in html:
        raise FetchError(f"Yuanta ratio missing __NUXT__ for {etf.ticker}")
    if len(html) < 5000:
        raise FetchError(f"Yuanta ratio HTML too small ({len(html)}) for {etf.ticker}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    html_path = dest.with_suffix(".html")
    html_path.write_text(html, encoding="utf-8")
    try:
        proc = subprocess.run(
            ["node", "-e", _YUANTA_EXTRACT_JS, str(html_path), url, etf.ticker],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise FetchError(
            "Yuanta extract requires Node.js on PATH (node -e ...)"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise FetchError(f"Yuanta Node extract timed out for {etf.ticker}") from exc
    if proc.returncode != 0:
        raise FetchError(
            f"Yuanta Node extract failed for {etf.ticker}: "
            f"rc={proc.returncode} stderr={proc.stderr[:500]!r}"
        )
    raw = proc.stdout.strip()
    if not raw.startswith("{"):
        raise FetchError(f"Yuanta extract did not return JSON for {etf.ticker}")
    dest.write_text(raw + "\n", encoding="utf-8")
    return dest



class _CathayHttpResp:
    """Minimal response wrapper (status_code / text / json) for cwapi calls."""

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text

    def json(self) -> Any:
        return json.loads(self.text)


def _cathay_get(url: str, params: dict[str, str], timeout: float) -> _CathayHttpResp:
    """GET a cwapi endpoint with browser TLS impersonation (curl_cffi).

    cwapi sits behind Akamai, which 403s non-browser TLS fingerprints (python
    requests, even with a browser User-Agent). curl_cffi impersonating Chrome passes.
    """
    from curl_cffi import requests as cffi_requests  # lazy: only Cathay needs it

    resp = cffi_requests.get(
        url,
        params=params,
        impersonate="chrome",
        headers={
            "Referer": CATHAY_REFERER,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        },
        timeout=timeout,
    )
    return _CathayHttpResp(resp.status_code, resp.text)


def _cathay_api_json(
    cfg: AppConfig, url: str, params: dict[str, str], *, what: str
) -> dict[str, Any]:
    """Call cwapi with retries on network errors; fail fast (no retry) on HTTP 403."""
    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    shown = url + "?" + "&".join(f"{k}={v}" for k, v in params.items())
    last_exc: Exception | None = None
    resp: _CathayHttpResp | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = _cathay_get(url, params, timeout)
            break
        except Exception as exc:  # noqa: BLE001 — curl_cffi raises its own error types
            last_exc = exc
            logger.warning("Cathay GET %s attempt %s/%s failed: %s", shown, attempt, retries, exc)
            if attempt < retries:
                time.sleep(backoff * attempt)
    if resp is None:
        raise FetchError(f"Cathay {what} GET failed after {retries} tries: {shown}: {last_exc}")
    if resp.status_code == 403:
        # Akamai WAF block, not a transient error: fail at once (no retry).
        raise FetchError(f"Cathay cwapi Akamai WAF HTTP 403 block (not retried): {shown}")
    if resp.status_code != 200:
        raise FetchError(f"Cathay {what} HTTP {resp.status_code}: {shown}")
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"Cathay {what} non-JSON response: {shown}") from exc
    if not isinstance(payload, dict):
        raise FetchError(f"Cathay {what} unexpected JSON shape: {shown}")
    return payload


def _cathay_int(value: Any) -> int:
    return int(float(str(value).replace(",", "").strip() or 0))


def check_cathay_share_units(
    rows: list[dict[str, Any]], fund_nav: float | None, ticker: str
) -> None:
    """Guard against unit mistakes (e.g. 張 vs 股, off by 1000x).

    implied price = weight% * fund NAV / shares must be a plausible TWD stock price.
    The median over rows with weight >= 0.5% has to fall in [5, 10000].
    """
    if not fund_nav or fund_nav <= 0:
        return
    prices = sorted(
        (r["weight_pct"] / 100.0 * fund_nav) / r["shares"]
        for r in rows
        if r["shares"] > 0 and r["weight_pct"] >= 0.5
    )
    if not prices:
        return
    median = prices[len(prices) // 2]
    if not 5.0 <= median <= 10000.0:
        raise FetchError(
            f"Cathay share-unit sanity check failed for {ticker}: "
            f"median implied price {median:.4g} TWD (expected 5..10000); "
            "cwapi volumn is not in 股?"
        )


def _cathay_assets(
    cfg: AppConfig, fund_code: str, search_date: date
) -> tuple[date | None, float | None, str]:
    payload = _cathay_api_json(
        cfg,
        CATHAY_ASSETS,
        {"FundCode": fund_code, "SearchDate": search_date.isoformat()},
        what="GetETFAssets",
    )
    res = payload.get("result") or {}
    pre = str(res.get("preDate") or "").strip().replace("/", "-")
    nav = _cathay_int(res.get("fundNav")) if res.get("fundNav") else None
    note = f"returnCode={payload.get('returnCode')} msg={payload.get('returnMessage')!r}"
    if not pre:
        return None, nav, note
    try:
        return date.fromisoformat(pre), nav, note
    except ValueError:
        return None, nav, f"bad preDate {pre!r}"


def _cathay_latest_date(cfg: AppConfig, fund_code: str) -> tuple[date, float | None]:
    """Latest published holdings date (and fund NAV) via GetETFAssets.preDate.

    Steps back from today (Taipei) over up to 10 days until cwapi reports a date;
    cwapi answers the latest published business day <= SearchDate, and nothing on
    non-business days.
    """
    today = today_taipei()
    last_note = "no data"
    for back in range(0, 10):
        pre, nav, note = _cathay_assets(cfg, fund_code, today - timedelta(days=back))
        if pre is not None:
            return pre, nav
        last_note = note
    raise FetchError(f"Cathay latest holdings date not found for {fund_code}: {last_note}")


def fetch_cathay_holdings(
    cfg: AppConfig,
    etf: EtfConfig,
    dest: Path,
    *,
    as_of: date | None = None,
) -> Path:
    """Download full daily holdings (all constituents, shares in 股 + weight %) from Cathay cwapi.

    GetETFDetailStockList?FundCode=..&SearchDate=YYYY-MM-DD returns every stock with
    volumn (shares, unit 股; rounded to 1,000 for some funds) and weights (%).
    With as_of=None the latest published date is detected via GetETFAssets.preDate.
    """
    fund_code = (etf.fund_code or "").strip()
    if not fund_code:
        raise FetchError(f"Cathay holdings require fund_code for {etf.ticker}")
    if as_of is None:
        as_of, fund_nav = _cathay_latest_date(cfg, fund_code)
    else:
        pre, fund_nav, note = _cathay_assets(cfg, fund_code, as_of)
        if pre != as_of:
            raise FetchError(
                f"Cathay has no holdings dated {as_of} for {etf.ticker} (preDate={pre}; {note})"
            )

    params = {"FundCode": fund_code, "SearchDate": as_of.isoformat()}
    logger.info("Cathay holdings %s %s", CATHAY_STOCKS, params)
    payload = _cathay_api_json(cfg, CATHAY_STOCKS, params, what="GetETFDetailStockList")
    if str(payload.get("returnCode")) != "2000" or not payload.get("success"):
        raise FetchError(
            f"Cathay holdings API error for {etf.ticker}: "
            f"returnCode={payload.get('returnCode')} msg={payload.get('returnMessage')!r}"
        )
    raw_rows = payload.get("result") or []
    if not isinstance(raw_rows, list) or not raw_rows:
        raise FetchError(f"Cathay holdings empty stock list for {etf.ticker} {as_of}")
    holdings: list[dict[str, Any]] = []
    for h in raw_rows:
        if not isinstance(h, dict):
            continue
        code = h.get("stockCode") or h.get("stock_code")
        if code is None or str(code).strip() == "":
            continue
        try:
            shares = _cathay_int(h.get("volumn"))
            weight = float(str(h.get("weights") or 0).replace(",", "").replace("%", ""))
        except (TypeError, ValueError) as exc:
            raise FetchError(f"Cathay holdings bad number for {etf.ticker}: {h!r}") from exc
        holdings.append(
            {
                "stock_code": str(code).strip(),
                "stock_name": h.get("stockName") or h.get("stock_name") or "",
                "shares": shares,
                "weight_pct": weight,
            }
        )
    if not holdings:
        raise FetchError(f"Cathay holdings parsed 0 holdings for {etf.ticker}")
    check_cathay_share_units(holdings, fund_nav, etf.ticker)
    out = {
        "source_url": etf.source_page
        or f"https://www.cathaysite.com.tw/ETF/detail/E{fund_code}",
        "api_url": f"{CATHAY_STOCKS}?FundCode={fund_code}&SearchDate={as_of.isoformat()}",
        "ticker": etf.ticker,
        "fund_code": fund_code,
        "snapshot_date": as_of.isoformat(),
        "holdings": holdings,
        "shares_note": "official_cwapi_volumn_shares_unit_gu",
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest


# Last official-cwapi error per Cathay ticker (kept so a stale-fallback rejection can
# still report the original reason, e.g. the Akamai 403).
CATHAY_LAST_ERROR: dict[str, str] = {}


def fetch_uobam_pcf(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Download UOBAM (大華銀投信) official WebSitePcfRequest JSON.

    zdsetf does not track passive 00918. Official PCF API returns equity
    holdings with real share counts (qty) and weight_pct. Non-stock rows
    (Cash / Margin) are dropped at parse time.

    Some OpenSSL/CA bundles lack the Chunghwa Telecom intermediate used by
    uobam.com.tw; on SSL failure we retry with verify=False (same class of
    workaround as Yuanta curl fallback).
    """
    import json
    import re
    from datetime import datetime, timezone, timedelta
    import urllib3

    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    session.headers["User-Agent"] = UOBAM_BROWSER_UA
    session.headers["Referer"] = etf.source_page or (UOBAM_BASE + "/")
    session.headers["Accept"] = "application/json, text/plain, */*"
    fund_code = (etf.fund_code or "").strip()
    if not fund_code:
        raise FetchError(f"UOBAM PCF requires fund_code for {etf.ticker}")
    url = UOBAM_PCF_API
    params = {"fundID": fund_code}
    logger.info("UOBAM PCF %s fundID=%s", url, fund_code)

    resp = None
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        for verify in (True, False):
            try:
                if not verify:
                    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
                resp = session.get(url, params=params, timeout=timeout, verify=verify)
                if not verify:
                    logger.warning(
                        "UOBAM PCF SSL verify disabled for %s (incomplete CA chain)",
                        etf.ticker,
                    )
                last_exc = None
                break
            except requests.RequestException as exc:
                last_exc = exc
                logger.warning(
                    "UOBAM GET verify=%s attempt %s/%s failed: %s",
                    verify,
                    attempt,
                    retries,
                    exc,
                )
        if resp is not None:
            break
        if attempt < retries:
            time.sleep(backoff * attempt)
    if resp is None:
        raise FetchError(f"UOBAM PCF GET failed after {retries} tries: {url}: {last_exc}")
    if resp.status_code != 200:
        raise FetchError(f"UOBAM PCF HTTP {resp.status_code}: {url}?fundID={fund_code}")
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"UOBAM PCF non-JSON for {etf.ticker}") from exc
    rows = payload.get("result") or []
    if not isinstance(rows, list) or not rows:
        raise FetchError(f"UOBAM PCF empty result for {etf.ticker}")

    def _dotnet_date_to_iso(raw: object) -> str:
        m = re.search(r"/Date\((\d+)", str(raw or ""))
        if not m:
            return ""
        ms = int(m.group(1))
        dt = datetime.fromtimestamp(ms / 1000, tz=timezone(timedelta(hours=8)))
        return dt.strftime("%Y-%m-%d")

    ds = _dotnet_date_to_iso(payload.get("datadate")) or _dotnet_date_to_iso(
        payload.get("publish")
    )
    if not ds:
        raise FetchError(f"UOBAM PCF missing datadate for {etf.ticker}")

    holdings = []
    for h in rows:
        if not isinstance(h, dict):
            continue
        if str(h.get("kind") or "").lower() != "stock":
            continue
        code = h.get("code") or h.get("stock_code")
        if code is None or str(code).strip() == "":
            continue
        code_s = str(code).strip()
        if not any(ch.isdigit() for ch in code_s):
            continue
        try:
            w = float(h.get("weight") if h.get("weight") is not None else h.get("weight_pct") or 0)
        except (TypeError, ValueError):
            w = 0.0
        qty_raw = h.get("qty", h.get("shares", 0))
        try:
            if isinstance(qty_raw, (int, float)):
                shares = int(round(float(qty_raw)))
            else:
                s = str(qty_raw or "0").replace(",", "").strip()
                shares = int(round(float(s))) if s and s != "-" else 0
        except (TypeError, ValueError):
            shares = 0
        holdings.append(
            {
                "stock_code": code_s,
                "stock_name": h.get("cName") or h.get("stock_name") or h.get("name") or "",
                "shares": shares,
                "weight_pct": w,
            }
        )
    if not holdings:
        raise FetchError(f"UOBAM PCF parsed 0 stock holdings for {etf.ticker}")

    out = {
        "source_url": etf.source_page
        or f"{UOBAM_BASE}/fund/etf/pcf?fundID={fund_code}",
        "api_url": f"{url}?fundID={fund_code}",
        "ticker": etf.ticker,
        "fund_code": fund_code,
        "etf002": payload.get("etf002") or etf.ticker,
        "twName": payload.get("twName"),
        "snapshot_date": ds,
        "holdings": holdings,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest



def fetch_capital_buyback(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Download Capital Fund (群益投信) official CFWeb /api/etf/buyback JSON.

    Used when zdsetf does not track the ticker (typical for Capital passives
    such as 00919). Requires fund_code = official product id (e.g. 195 for
    00919; same id as /etf/product/detail/{id}/portfolio). Returns equity
    stocks with real share counts and weights; bonds/futures/RP omitted.
    As-of date uses pcf.date2 (portfolio date shown on the official page).
    """
    import json

    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    session.headers["Accept"] = "application/json, text/plain, */*"
    session.headers["Content-Type"] = "application/json"
    session.headers["Referer"] = etf.source_page or (CAPITAL_BASE + "/")
    fund_code = (etf.fund_code or "").strip()
    if not fund_code:
        raise FetchError(f"Capital buyback requires fund_code for {etf.ticker}")
    # API accepts numeric or string fundId
    try:
        fund_id_payload: int | str = int(fund_code)
    except ValueError:
        fund_id_payload = fund_code
    url = CAPITAL_BUYBACK
    logger.info("Capital buyback %s fundId=%s", url, fund_code)

    resp = None
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = session.post(
                url, json={"fundId": fund_id_payload}, timeout=timeout
            )
            last_exc = None
            break
        except requests.RequestException as exc:
            last_exc = exc
            logger.warning(
                "Capital buyback POST attempt %s/%s failed: %s",
                attempt,
                retries,
                exc,
            )
            if attempt < retries:
                time.sleep(backoff * attempt)
    if resp is None:
        raise FetchError(
            f"Capital buyback POST failed after {retries} tries: {url}: {last_exc}"
        )
    if resp.status_code != 200:
        raise FetchError(
            f"Capital buyback HTTP {resp.status_code}: {url} fundId={fund_code}"
        )
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"Capital buyback non-JSON for {etf.ticker}") from exc
    if payload.get("code") not in (200, "200"):
        raise FetchError(
            f"Capital buyback API error for {etf.ticker}: "
            f"code={payload.get('code')} msg={payload.get('message')!r}"
        )
    data = payload.get("data") or {}
    pcf = data.get("pcf") or {}
    rows = data.get("stocks") or []
    if not isinstance(rows, list) or not rows:
        raise FetchError(f"Capital buyback empty stocks for {etf.ticker}")

    raw_date = pcf.get("date2") or pcf.get("date1") or ""
    ds = str(raw_date).strip().replace("/", "-")
    if not ds:
        raise FetchError(f"Capital buyback missing date2 for {etf.ticker}")

    holdings = []
    for h in rows:
        if not isinstance(h, dict):
            continue
        code = h.get("stocNo") or h.get("stock_code") or h.get("code")
        if code is None or str(code).strip() == "":
            continue
        code_s = str(code).strip()
        if not any(ch.isdigit() for ch in code_s):
            continue
        try:
            w_raw = h.get("weightRound")
            if w_raw is None:
                w_raw = h.get("weight")
            if w_raw is None:
                w_raw = h.get("weight_pct")
            w = float(w_raw or 0)
        except (TypeError, ValueError):
            w = 0.0
        qty_raw = h.get("share", h.get("shares", 0))
        try:
            if isinstance(qty_raw, (int, float)):
                shares = int(round(float(qty_raw)))
            else:
                s = str(qty_raw or "0").replace(",", "").strip()
                shares = int(round(float(s))) if s and s != "-" else 0
        except (TypeError, ValueError):
            shares = 0
        holdings.append(
            {
                "stock_code": code_s,
                "stock_name": h.get("stocName") or h.get("stock_name") or h.get("name") or "",
                "shares": shares,
                "weight_pct": w,
            }
        )
    if not holdings:
        raise FetchError(f"Capital buyback parsed 0 stock holdings for {etf.ticker}")

    out = {
        "source_url": etf.source_page
        or f"{CAPITAL_BASE}/etf/product/detail/{fund_code}/portfolio",
        "api_url": url,
        "ticker": etf.ticker,
        "fund_code": fund_code,
        "fund_name": pcf.get("fundName"),
        "snapshot_date": ds,
        "holdings": holdings,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest




class _NonStrictX509Adapter(requests.adapters.HTTPAdapter):
    """HTTPS adapter that keeps full certificate verification but clears
    VERIFY_X509_STRICT (default on Python 3.13+).

    kgifund.com.tw serves a CA chain whose intermediate lacks a Subject Key
    Identifier, which strict mode rejects ("Missing Subject Key Identifier")
    although the chain is otherwise valid (curl / browsers accept it).
    """

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        import ssl

        ctx = ssl.create_default_context()
        strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
        if strict:
            ctx.verify_flags &= ~strict
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)


def fetch_kgi_holdings(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Download KGI (凱基投信) official Fund/Detail page and extract stock holdings.

    zdsetf does not track passive 009816 (404). The official fund detail page
    (server-rendered HTML, ``/Fund/Detail?fundID=J023``) carries the 持股比重
    section with a dated stock table (股票代號／股票名稱／股數／權重(%)), i.e.
    real share counts and weights. Futures / cash rows are not part of the
    stock table and are ignored.
    """
    import html as _html
    import json
    import re

    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    session.mount(KGI_BASE, _NonStrictX509Adapter())
    session.headers["User-Agent"] = KGI_BROWSER_UA
    session.headers["Accept"] = "text/html,application/xhtml+xml,*/*;q=0.8"
    fund_code = (etf.fund_code or "").strip()
    if not fund_code:
        raise FetchError(f"KGI fund detail requires fund_code for {etf.ticker}")
    url = KGI_FUND_DETAIL.format(fund_code=fund_code)
    logger.info("KGI fund detail %s", url)
    resp = _retry_get(session, url, retries=retries, backoff=backoff, timeout=timeout)
    if resp.status_code != 200:
        raise FetchError(f"KGI fund detail HTTP {resp.status_code}: {url}")
    resp.encoding = resp.encoding or "utf-8"
    text = resp.text

    def _cell(raw: str) -> str:
        return _html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()

    # Date shown under the 持股比重 title, e.g. <p class="fund-asset__date">(2026/10/12)</p>
    sec = text.find('id="FundDetail-06"')
    m_date = re.search(r'fund-asset__date">\s*\((\d{4}/\d{1,2}/\d{1,2})\)', text[sec:] if sec >= 0 else text)
    if not m_date:
        raise FetchError(f"KGI fund detail missing holdings date for {etf.ticker}")
    y, mo, d = (int(x) for x in m_date.group(1).split("/"))
    ds = f"{y:04d}-{mo:02d}-{d:02d}"

    holdings: list[dict[str, Any]] = []
    for body in re.findall(r"<table[^>]*>(.*?)</table>", text, re.S):
        heads = [_cell(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", body, re.S)]
        if not heads or heads[0] != "股票代號":
            continue
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
            cells = [_cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) < 4:
                continue
            code_s = cells[0].strip().upper()
            if not code_s or not any(ch.isdigit() for ch in code_s):
                continue
            try:
                shares = int(round(float(cells[2].replace(",", "") or 0)))
            except ValueError:
                shares = 0
            try:
                w = float(cells[3].replace(",", "").replace("%", "") or 0)
            except ValueError:
                w = 0.0
            holdings.append(
                {
                    "stock_code": code_s,
                    "stock_name": cells[1],
                    "shares": shares,
                    "weight_pct": w,
                }
            )
        if holdings:
            break  # first stock table only (avoid duplicate desktop/mobile copies)
    if not holdings:
        raise FetchError(f"KGI fund detail parsed 0 stock holdings for {etf.ticker}")

    out = {
        "source_url": etf.source_page or url,
        "api_url": url,
        "ticker": etf.ticker,
        "fund_code": fund_code,
        "fund_name": etf.name,
        "snapshot_date": ds,
        "holdings": holdings,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest


def fetch_sinopac_pcf(cfg: AppConfig, etf: EtfConfig, dest: Path) -> Path:
    """Download SinoPac SITC (永豐投信) official 現金申購買回清單 page and extract stock holdings.

    Server-rendered HTML (``/SinopacEtfs/Etfs/SinglePcf/{ticker}``) carries
    ``資料日期：YYYY/MM/DD`` followed by the 股票 table
    (證券代碼／證券名稱／股數／佔基金淨資產之權重(%)), i.e. real share counts and
    weights. The desktop table (``tab_sh-w``) is used; mobile per-stock copies
    are ignored.
    """
    import html as _html
    import json
    import re

    timeout = float(cfg.fetch.get("timeout_sec", 60))
    retries = int(cfg.fetch.get("retries", 3))
    backoff = float(cfg.fetch.get("retry_backoff_sec", 2))
    session = _session(cfg)
    session.headers["User-Agent"] = SINOPAC_BROWSER_UA
    session.headers["Accept"] = "text/html,application/xhtml+xml,*/*;q=0.8"
    url = SINOPAC_PCF.format(ticker=etf.ticker)
    logger.info("SinoPac PCF %s", url)
    resp = _retry_get(session, url, retries=retries, backoff=backoff, timeout=timeout)
    if resp.status_code != 200:
        raise FetchError(f"SinoPac PCF HTTP {resp.status_code}: {url}")
    resp.encoding = "utf-8"
    text = resp.text

    def _cell(raw: str) -> str:
        return _html.unescape(re.sub(r"<[^>]+>", "", raw)).replace("\xa0", " ").strip()

    m_date = re.search(r"資料日期\s*[:：]\s*(\d{4})/(\d{1,2})/(\d{1,2})", text)
    if not m_date:
        raise FetchError(f"SinoPac PCF missing 資料日期 for {etf.ticker}")
    ds = f"{int(m_date.group(1)):04d}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"

    holdings: list[dict[str, Any]] = []
    for tag, body in re.findall(r"(<table[^>]*>)(.*?)</table>", text, re.S):
        if "tab_sh-w" not in tag:
            continue
        heads = [_cell(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", body, re.S)]
        if len(heads) < 4 or heads[0] != "證券代碼" or heads[1] != "證券名稱":
            continue
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
            cells = [_cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) < 4:
                continue
            code_s = cells[0].strip().upper()
            if not code_s or not any(ch.isdigit() for ch in code_s):
                continue
            try:
                shares = int(round(float(cells[2].replace(",", "") or 0)))
            except ValueError:
                shares = 0
            try:
                w = float(cells[3].replace(",", "").replace("%", "") or 0)
            except ValueError:
                w = 0.0
            holdings.append(
                {
                    "stock_code": code_s,
                    "stock_name": cells[1],
                    "shares": shares,
                    "weight_pct": w,
                }
            )
        if holdings:
            break
    if not holdings:
        raise FetchError(f"SinoPac PCF parsed 0 stock holdings for {etf.ticker}")

    out = {
        "source_url": etf.source_page or url,
        "api_url": url,
        "ticker": etf.ticker,
        "fund_code": etf.fund_code,
        "fund_name": etf.name,
        "snapshot_date": ds,
        "holdings": holdings,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest


def fetch_etf_holdings(
    cfg: AppConfig,
    etf: EtfConfig,
    *,
    allow_fallback: bool = True,
) -> tuple[Path, str]:
    """
    Fetch primary issuer Excel; on failure optionally fallback to zdsetf JSON.
    Returns (path, kind) where kind is 'uni_excel' | 'fh_excel' | 'zdsetf' | 'yuanta' | 'cathay' | 'uobam' | 'kgi' | 'sinopac' | 'capital'.

    Capital Fund (群益投信), Fubon (富邦投信), CTBC (中國信託投信),
    Nomura (野村投信), Allianz (安聯投信), Cathay (國泰投信),
    J.P. Morgan AM Taiwan / 摩根投信 (jpm), Taishin / 台新投信 (taishin),
    First Securities Investment Trust / 第一金投信 (fsitc),
    and Mega Funds / 兆豐投信 (mega)
    have no reliable public Excel/CSV download URL for automation; for issuer in
    {"fubon", "ctbc", "nomura", "allianz", "jpm", "taishin", "fsitc", "mega"}
    we archive via zdsetf.com snapshot, which mirrors the official portfolio/PCF
    page (source_url points at websys.fsit.com.tw /
    ctbcinvestments.com / nomurafunds.com.tw / etf.allianzgi.com.tw /
    am.jpmorgan.com / tsit.com.tw / fsitc.com.tw / megafunds.com.tw).
    Capital (capital): try zdsetf first (actives like 00992A); on failure use
    official CFWeb /api/etf/buyback (passives like 00919; real shares).
    Cathay (cathay): official cwapi GetETFDetailStockList first (full holdings,
    shares in 股 + weights, via curl_cffi); zdsetf mirror only as fallback.
    """
    stamp = today_taipei().isoformat()
    raw_dir = cfg.raw_dir / etf.ticker

    # Primary path for UOBAM / 大華銀投信 passive ETFs: official WebSitePcfRequest.
    # zdsetf does not track 00918 (404).
    if etf.issuer == "uobam":
        path = raw_dir / f"{etf.ticker}_{stamp}_uobam.json"
        fetch_uobam_pcf(cfg, etf, path)
        return path, "uobam"

    # Primary path for KGI / 凱基投信 passive ETFs: official Fund/Detail HTML 持股比重.
    # zdsetf does not track 009816 (404).
    if etf.issuer == "kgi":
        path = raw_dir / f"{etf.ticker}_{stamp}_kgi.json"
        fetch_kgi_holdings(cfg, etf, path)
        return path, "kgi"

    # Primary path for SinoPac SITC / 永豐投信 active ETFs: official 現金申購買回清單 HTML.
    if etf.issuer == "sinopac":
        path = raw_dir / f"{etf.ticker}_{stamp}_sinopac.json"
        fetch_sinopac_pcf(cfg, etf, path)
        return path, "sinopac"

    # Primary path for Yuanta (元大投信) passive ETFs: official ratio SSR → JSON.
    if etf.issuer == "yuanta":
        path = raw_dir / f"{etf.ticker}_{stamp}_yuanta.json"
        fetch_yuanta_ratio(cfg, etf, path)
        return path, "yuanta"

    # Cathay: official cwapi GetETFDetailStockList (full holdings, exact shares) is primary
    # for 00881 / 00878 / 00400A; zdsetf.com mirror is the fallback if cwapi fails.
    if etf.issuer == "cathay":
        path_c = raw_dir / f"{etf.ticker}_{stamp}_cathay.json"
        try:
            fetch_cathay_holdings(cfg, etf, path_c)
            CATHAY_LAST_ERROR.pop(etf.ticker, None)
            return path_c, "cathay"
        except FetchError as exc:
            CATHAY_LAST_ERROR[etf.ticker] = str(exc)
            logger.warning(
                "Cathay official cwapi failed for %s (%s); trying zdsetf fallback",
                etf.ticker,
                exc,
            )
            if not allow_fallback:
                raise
            path_z = raw_dir / f"{etf.ticker}_{stamp}_zdsetf.json"
            try:
                fetch_zdsetf_snapshot(cfg, etf.ticker, path_z)
            except FetchError as exc_z:
                raise FetchError(f"{exc}; zdsetf fallback also failed: {exc_z}") from exc_z
            return path_z, "zdsetf"

    # Capital: prefer zdsetf when available (actives like 00992A / 00982A).
    # Passives such as 00919 are not on zdsetf → official CFWeb buyback API
    # (real share qty + weights; fund_code = product id e.g. 195).
    if etf.issuer == "capital":
        path_z = raw_dir / f"{etf.ticker}_{stamp}_zdsetf.json"
        try:
            fetch_zdsetf_snapshot(cfg, etf.ticker, path_z)
            return path_z, "zdsetf"
        except FetchError as exc:
            logger.warning(
                "Capital zdsetf unavailable for %s (%s); trying official buyback",
                etf.ticker,
                exc,
            )
            path_c = raw_dir / f"{etf.ticker}_{stamp}_capital.json"
            fetch_capital_buyback(cfg, etf, path_c)
            return path_c, "capital"

    # CTBC: official public PCF first; zdsetf only as fallback.
    if etf.issuer == "ctbc":
        from .ctbc_holdings import PcfReader, _safe_error, parse_ctbc_pcf
        from .utils import write_json

        path_c = raw_dir / f"{etf.ticker}_{stamp}_ctbc.json"
        try:
            payload = PcfReader(cfg, etf).latest(today_taipei())
            write_json(path_c, payload)
            parse_ctbc_pcf(path_c, etf.ticker, cfg.placeholder)
            return path_c, "ctbc"
        except Exception as exc:  # noqa: BLE001
            reason = _safe_error(exc)
            if not allow_fallback:
                raise FetchError(reason) from None
            logger.warning("CTBC official PCF failed for %s (%s); trying zdsetf fallback", etf.ticker, reason)
            path_z = raw_dir / f"{etf.ticker}_{stamp}_zdsetf.json"
            try:
                fetch_zdsetf_snapshot(cfg, etf.ticker, path_z)
            except FetchError as exc_z:
                raise FetchError(f"{reason}; zdsetf fallback also failed: {exc_z}") from exc_z
            return path_z, "zdsetf"

    # Primary path for fubon / nomura / allianz / jpm / taishin / fsitc / mega / ab: zdsetf mirror (no Excel API).
    if etf.issuer in ("fubon", "nomura", "allianz", "jpm", "taishin", "fsitc", "mega", "ab"):
        path = raw_dir / f"{etf.ticker}_{stamp}_zdsetf.json"
        fetch_zdsetf_snapshot(cfg, etf.ticker, path)
        return path, "zdsetf"

    try:
        if etf.issuer == "uni":
            path = raw_dir / f"{etf.ticker}_{stamp}_uni.xlsx"
            fetch_uni_excel(cfg, etf, path)
            return path, "uni_excel"
        if etf.issuer == "fh":
            path = raw_dir / f"{etf.ticker}_{stamp}_fh.xlsx"
            fetch_fh_excel(cfg, etf, path)
            return path, "fh_excel"
        raise FetchError(f"unknown issuer {etf.issuer}")
    except FetchError as exc:
        logger.error("Primary fetch failed for %s: %s", etf.ticker, exc)
        if not allow_fallback:
            raise
        path = raw_dir / f"{etf.ticker}_{stamp}_zdsetf.json"
        fetch_zdsetf_snapshot(cfg, etf.ticker, path)
        return path, "zdsetf"
