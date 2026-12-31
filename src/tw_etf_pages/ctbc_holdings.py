
"""CTBC 00406A / 00995A: full public holdings from the official 申購買回清單 (PCF).

The official date is the PCF 公告日, which is usually published during the previous
trading day. ETFHoldingWeight uses the previous day's NAV date and must not be
archived under the same date directly.
"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import requests

from .compare import compare_snapshots, list_snapshot_dates, previous_snapshot_date, save_change_report, save_snapshot
from .config import AppConfig, EtfConfig, PlaceholderPolicy
from .ctbc_derivatives import API, PAGE, CtbcClient
from .parse import _holding, _snapshot, parse_zdsetf_snapshot
from .utils import normalize_stock_code, read_json, today_taipei, write_json

logger = logging.getLogger(__name__)
SOURCE = "ctbc"
PAUSE = 2.0
LOOKBACK_DAYS = 21
LOOKAHEAD_DAYS = 21
MAX_CATCHUP_DAYS = 90

_last_request: float | None = None
_shared: tuple["PacedCtbcClient", dict[str, str]] | None = None


class CtbcHoldingsError(RuntimeError):
    pass


class PacedCtbcClient(CtbcClient):
    def __init__(self, timeout: float = 30) -> None:
        super().__init__(timeout=timeout)

    def _post(self, ep: str, body: dict[str, Any]) -> Any:
        global _last_request
        if _last_request is not None and PAUSE > 0:
            wait = PAUSE - (time.monotonic() - _last_request)
            if wait > 0:
                time.sleep(wait)
        try:
            return super()._post(ep, body)
        except requests.RequestException as exc:
            # The anonymous session token is sent as a query parameter; never log the URL.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            raise CtbcHoldingsError(f"CTBC {ep}: {detail}") from None
        finally:
            _last_request = time.monotonic()


def _client(cfg: AppConfig) -> tuple[PacedCtbcClient, dict[str, str]]:
    global _shared
    if _shared is None:
        c = PacedCtbcClient(timeout=float(cfg.fetch.get("timeout_sec", 30)))
        c.auth()
        _shared = (c, c.fid_map())
    return _shared


def _date(value: Any) -> date:
    s = str(value or "").strip().replace("/", "-")
    return date.fromisoformat(s)


def _number(value: Any, field: str) -> float:
    if value is None or isinstance(value, bool) or str(value).strip() == "":
        raise CtbcHoldingsError(f"CTBC missing {field}")
    try:
        n = float(str(value).replace(",", "").strip())
    except ValueError:
        raise CtbcHoldingsError(f"CTBC invalid {field}: {value!r}") from None
    if not math.isfinite(n):
        raise CtbcHoldingsError(f"CTBC invalid {field}: {value!r}")
    return n


class PcfReader:
    def __init__(self, cfg: AppConfig, etf: EtfConfig) -> None:
        self.client, fids = _client(cfg)
        self.etf = etf
        fid = fids.get(etf.fund_code or etf.ticker)
        if not fid:
            raise CtbcHoldingsError(f"CTBC: no FID for {etf.ticker}")
        self.fid = fid
        self.cache: dict[date, dict[str, Any] | None] = {}

    def get(self, d: date) -> dict[str, Any] | None:
        if d in self.cache:
            return self.cache[d]
        data = self.client._post("etf/Buyback", {"FID": self.fid, "StartDate": d.isoformat()})
        if not isinstance(data, dict) or "Data" not in data:
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker} {d}: unexpected PCF response")
        funds = data.get("Data")
        if not funds:
            if data.get("Detail"):
                raise CtbcHoldingsError(f"CTBC {self.etf.ticker} {d}: PCF details without fund data")
            self.cache[d] = None
            return None
        if not isinstance(funds, list) or len(funds) != 1:
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker} {d}: unexpected fund list")
        fund = funds[0]
        if fund.get("ETF_ID") != self.etf.ticker or fund.get("FID") != self.fid:
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker} {d}: fund mismatch")
        actual = _date(fund.get("公告日"))
        if actual != d:
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker}: requested {d}, got {actual}")
        payload = {
            "ticker": self.etf.ticker,
            "source_url": self.etf.source_page or PAGE.format(ticker=self.etf.ticker),
            "api_url": API + "etf/Buyback",
            "snapshot_date": actual.isoformat(),
            "nav_date": _date(fund["淨值日期"]).isoformat() if fund.get("淨值日期") else None,
            "FID": self.fid,
            "Detail": data.get("Detail"),
        }
        self.cache[d] = payload
        return payload

    def latest(self, today: date) -> dict[str, Any]:
        current = None
        for i in range(LOOKBACK_DAYS + 1):
            d = today - timedelta(days=i)
            if d.weekday() >= 5:
                continue
            current = self.get(d)
            if current is not None:
                break
        if current is None:
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker}: no PCF found up to {today}")

        # CTBC publishes the next trading day's PCF in advance. The official portfolio
        # tells us the latest NAV date, so we only scan forward when a newer PCF exists.
        portfolio = self.client.holding_weight(self.fid, today)
        assets = (portfolio or {}).get("FundAssets") or []
        portfolio_raw = assets[0].get("資料日期") if assets else None
        if not portfolio_raw or not current.get("nav_date"):
            raise CtbcHoldingsError(f"CTBC {self.etf.ticker}: cannot determine latest PCF date")
        portfolio_date = _date(portfolio_raw)
        if portfolio_date <= _date(current["nav_date"]):
            return current

        for i in range(1, LOOKAHEAD_DAYS + 1):
            d = today + timedelta(days=i)
            if d.weekday() >= 5:
                continue
            found = self.get(d)
            if found is not None:
                return found
        raise CtbcHoldingsError(
            f"CTBC {self.etf.ticker}: portfolio dated {portfolio_date}, but next PCF not found"
        )


def parse_ctbc_pcf(
    path: Path,
    ticker: str,
    policy: PlaceholderPolicy,
    names: dict[str, str] | None = None,
) -> dict[str, Any]:
    data = read_json(path)
    if data.get("ticker") != ticker:
        raise CtbcHoldingsError(f"CTBC {ticker}: raw ticker mismatch")
    as_of = _date(data.get("snapshot_date"))
    details = data.get("Detail")
    if not isinstance(details, list):
        raise CtbcHoldingsError(f"CTBC {ticker} {as_of}: missing PCF details")
    groups = [g for g in details if isinstance(g, dict) and g.get("Code") == "STOCK"]
    if len(groups) != 1:
        raise CtbcHoldingsError(f"CTBC {ticker} {as_of}: expected one stock group")
    group = groups[0]
    rows = group.get("Data")
    if not isinstance(rows, list) or not rows:
        raise CtbcHoldingsError(f"CTBC {ticker} {as_of}: empty stock list")

    holdings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("invtp_") != "STOCK":
            raise CtbcHoldingsError(f"CTBC {ticker} {as_of}: unexpected stock row")
        code = normalize_stock_code(row.get("code_") or "")
        if not code or code in seen:
            raise CtbcHoldingsError(f"CTBC {ticker} {as_of}: missing or duplicate stock code {code!r}")
        seen.add(code)
        qty = _number(row.get("qty_"), "股數")
        weight = _number(row.get("weights_"), "權重")
        if qty < 0 or not qty.is_integer() or not 0 <= weight <= 100:
            raise CtbcHoldingsError(f"CTBC {ticker} {as_of} {code}: invalid shares or weight")
        amount = None
        if row.get("amount_") not in (None, ""):
            amount = _number(row.get("amount_"), "市值")
        if row.get("cur_") == "TWD" and amount is not None and row.get("price_") not in (None, ""):
            price = _number(row.get("price_"), "價格")
            if qty > 0 and price > 0 and abs(qty * price - amount) > max(1.0, abs(amount) * 0.01):
                raise CtbcHoldingsError(f"CTBC {ticker} {as_of} {code}: share-unit check failed")
        name = (names or {}).get(code) or str(row.get("name_") or "").strip()
        holdings.append(_holding(code, name, int(qty), weight, policy, market_value=amount))

    total = sum(h["weight_pct"] for h in holdings)
    declared = _number(group.get("Sum"), "股票合計")
    tolerance = 0.005 * (len(holdings) + 1) + 0.011
    if abs(total - declared) > tolerance:
        raise CtbcHoldingsError(
            f"CTBC {ticker} {as_of}: stock weights sum to {total:.2f}, official total {declared:.2f}"
        )
    return _snapshot(
        ticker=ticker,
        as_of_date=as_of,
        holdings=holdings,
        source=SOURCE,
        raw_path=path,
        meta={
            "source_url": data.get("source_url"),
            "api_url": data.get("api_url"),
            "nav_date": data.get("nav_date"),
        },
    )


def _names(cfg: AppConfig, ticker: str, pending: list[dict[str, Any]] | None = None) -> dict[str, str]:
    """Keep previously displayed stock names (the old mirror used abbreviated names)."""
    names: dict[str, str] = {}
    for d in list_snapshot_dates(cfg.snapshots_dir, ticker):
        snap = read_json(cfg.snapshots_dir / ticker / f"{d.isoformat()}.json")
        for h in snap.get("holdings", []):
            if h.get("stock_name"):
                names[h["stock_code"]] = h["stock_name"]
    for snap in pending or []:
        for h in snap.get("holdings", []):
            if h.get("stock_name"):
                names[h["stock_code"]] = h["stock_name"]
    return names


def _archive(cfg: AppConfig, snapshot: dict[str, Any]) -> dict[str, Any]:
    ticker = snapshot["etf_ticker"]
    path = cfg.snapshots_dir / ticker / f"{snapshot['as_of_date']}.json"
    if path.exists():
        raise CtbcHoldingsError(f"{ticker}: refusing to overwrite existing snapshot {path.name}")
    save_snapshot(cfg, snapshot)
    logger.info("Archived snapshot %s", path)
    prev_d = previous_snapshot_date(cfg.snapshots_dir, ticker, _date(snapshot["as_of_date"]))
    report = None
    if prev_d is not None:
        prev = read_json(cfg.snapshots_dir / ticker / f"{prev_d.isoformat()}.json")
        report = compare_snapshots(prev, snapshot, cfg)
        save_change_report(cfg, report)
        logger.info("%s changes vs %s: %s", ticker, prev_d, report["summary"])
    return {"ticker": ticker, "snapshot": snapshot, "report": report}


def _safe_error(exc: Exception) -> str:
    return re.sub(r"token=[^&\s)'\"]+", "token=[redacted]", str(exc))


def process_ctbc(cfg: AppConfig, etf: EtfConfig, *, allow_fallback: bool = True) -> dict[str, Any]:
    """Archive every published CTBC PCF after the latest stored day, without rewriting history."""
    global _shared
    from .fetch import FetchError, fetch_zdsetf_snapshot

    ticker = etf.ticker
    dates = list_snapshot_dates(cfg.snapshots_dir, ticker)
    last = dates[-1] if dates else None
    try:
        reader = PcfReader(cfg, etf)
        latest = reader.latest(today_taipei())
        latest_date = _date(latest["snapshot_date"])

        if last is not None and latest_date < last:
            raise CtbcHoldingsError(
                f"CTBC official PCF is stale for {ticker}: {latest_date} < archived {last}"
            )
        if last == latest_date:
            path = cfg.snapshots_dir / ticker / f"{latest_date.isoformat()}.json"
            return {"ticker": ticker, "snapshot": read_json(path), "report": None}

        if last is not None and (latest_date - last).days > MAX_CATCHUP_DAYS:
            raise CtbcHoldingsError(
                f"CTBC {ticker}: gap from {last} to {latest_date} exceeds {MAX_CATCHUP_DAYS} days"
            )

        payloads: list[dict[str, Any]] = []
        if last is not None:
            d = last + timedelta(days=1)
            while d < latest_date:
                if d.weekday() < 5:
                    p = reader.get(d)
                    if p is not None:
                        payloads.append(p)
                d += timedelta(days=1)
        payloads.append(latest)

        names = _names(cfg, ticker)
        prev_count = 0
        if last is not None:
            prev_count = len(read_json(cfg.snapshots_dir / ticker / f"{last.isoformat()}.json").get("holdings", []))

        snapshots: list[dict[str, Any]] = []
        for p in payloads:
            raw = cfg.raw_dir / ticker / f"{ticker}_{p['snapshot_date']}_ctbc.json"
            write_json(raw, p)
            snap = parse_ctbc_pcf(raw, ticker, cfg.placeholder, names)
            count = snap["holdings_count"]
            if prev_count >= 10 and count < prev_count * 0.5:
                raise CtbcHoldingsError(
                    f"CTBC {ticker} {p['snapshot_date']}: only {count} stocks (previous {prev_count}); possibly incomplete"
                )
            prev_count = count
            for h in snap["holdings"]:
                names[h["stock_code"]] = h["stock_name"]
            snapshots.append(snap)
    except Exception as exc:  # noqa: BLE001
        _shared = None
        reason = _safe_error(exc)
        if not allow_fallback:
            raise FetchError(reason) from None
        logger.warning("CTBC official PCF failed for %s (%s); trying zdsetf fallback", ticker, reason)
        raw_z = cfg.raw_dir / ticker / f"{ticker}_{today_taipei().isoformat()}_zdsetf.json"
        try:
            fetch_zdsetf_snapshot(cfg, ticker, raw_z)
            fallback = parse_zdsetf_snapshot(raw_z, ticker, cfg.placeholder)
        except Exception as exc_z:  # noqa: BLE001
            raise FetchError(f"{reason}; zdsetf fallback also failed: {_safe_error(exc_z)}") from None
        fd = _date(fallback["as_of_date"])
        if not fallback.get("holdings"):
            raise FetchError(f"{reason}; zdsetf fallback has no holdings") from None
        if last is not None and fd <= last:
            raise FetchError(
                f"{reason}; zdsetf fallback is stale (as_of {fd}, latest archived {last})"
            ) from None
        _archive(cfg, fallback)
        # Keep the usable newer mirror data, but do not silently hide the official failure.
        raise FetchError(f"{reason}; newer zdsetf fallback archived for {fd}") from None

    result: dict[str, Any] = {}
    for snap in snapshots:
        result = _archive(cfg, snap)
    return result


def stale_ctbc_errors(cfg: AppConfig) -> list[str]:
    """Report CTBC snapshots lagging most other active ETFs by two or more weekdays."""
    latest: dict[str, date] = {}
    for etf in cfg.etfs:
        dates = list_snapshot_dates(cfg.snapshots_dir, etf.ticker)
        if dates:
            latest[etf.ticker] = dates[-1]
    others = sorted(
        latest[e.ticker]
        for e in cfg.etfs
        if e.issuer != "ctbc" and e.ticker.endswith("A") and e.ticker in latest
    )
    if not others:
        return []
    ref = others[len(others) // 2]
    out: list[str] = []
    for etf in cfg.etfs:
        if etf.issuer != "ctbc":
            continue
        d = latest.get(etf.ticker)
        if d is None:
            out.append(f"{etf.ticker}: CTBC has no holdings snapshot")
            continue
        lag = 0
        cur = d + timedelta(days=1)
        while cur <= ref:
            if cur.weekday() < 5:
                lag += 1
            cur += timedelta(days=1)
        if lag >= 2:
            out.append(
                f"{etf.ticker}: CTBC holdings stale (as_of {d}; other active ETFs median {ref})"
            )
    return out
