"""Cathay official cwapi GetETFDetailStockList: parsing, share units, fallback, 403."""

from __future__ import annotations

import copy
import dataclasses
import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tw_etf_pages import fetch as fetch_mod
from tw_etf_pages import pipeline as pipe_mod
from tw_etf_pages.config import load_config
from tw_etf_pages.parse import parse_cathay_weights

SAMPLES = {t: json.loads((ROOT / "samples" / f"cathay_cwapi_{t}.json").read_text(encoding="utf-8"))
           for t in ("00881", "00878", "00400A")}
EXPECT = {  # ticker -> (fund_code, holdings, top stock, top-stock shares in 股)
    "00881": ("CR", 30, "2330", 25_606_000),
    "00878": ("CN", 30, "2382", 185_698_000),
    "00400A": ("EA", 56, "2330", 1_378_000),
}


class _Resp:
    def __init__(self, status_code: int, body=None, text: str | None = None) -> None:
        self.status_code = status_code
        self.text = text if text is not None else json.dumps(body, ensure_ascii=False)

    def json(self):
        return json.loads(self.text)


def _serve(sample, calls=None, assets_dates=("2026-12-21",)):
    """Fake _cathay_get: assets answers preDate only for business days in assets_dates."""

    def fake(url, params, timeout):
        if calls is not None:
            calls.append((url.rsplit("/", 1)[-1], dict(params)))
        if url.endswith("GetETFAssets"):
            if params["SearchDate"] >= "2026-12-21" and params["SearchDate"] <= "2026-12-22":
                return _Resp(200, sample["assets"])
            return _Resp(200, {"result": None, "returnCode": "4005", "success": False,
                               "returnMessage": "查無資料"})
        if url.endswith("GetETFDetailStockList"):
            return _Resp(200, sample["stocks"])
        raise AssertionError(url)

    return fake


@pytest.mark.parametrize("ticker", ["00881", "00878", "00400A"])
def test_fetch_and_parse_full_holdings_in_shares(monkeypatch, tmp_path, ticker):
    fund_code, n, top, top_shares = EXPECT[ticker]
    cfg = load_config(ROOT)
    etf = cfg.etf(ticker)
    assert etf.fund_code == fund_code
    calls: list = []
    monkeypatch.setattr(fetch_mod, "_cathay_get", _serve(SAMPLES[ticker], calls))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    out = fetch_mod.fetch_cathay_holdings(cfg, etf, tmp_path / "raw.json")
    snap = parse_cathay_weights(out, ticker, cfg.placeholder)
    assert snap["source"] == "cathay"
    assert snap["as_of_date"] == "2026-12-21"
    assert snap["holdings_count"] == n  # FULL holdings, not top-10
    h = {x["stock_code"]: x for x in snap["holdings"]}
    assert h[top]["shares"] == top_shares  # exact 股 (commas stripped, never 張/1000x)
    assert all(isinstance(x["shares"], int) and x["shares"] > 0 for x in snap["holdings"])
    assert snap["meta"]["shares_note"] == "official_cwapi_volumn_shares_unit_gu"
    stock_calls = [c for c in calls if c[0] == "GetETFDetailStockList"]
    assert stock_calls == [("GetETFDetailStockList", {"FundCode": fund_code, "SearchDate": "2026-12-21"})]


def test_latest_date_steps_back_over_weekend(monkeypatch, tmp_path):
    cfg = load_config(ROOT)
    calls: list = []
    sample = copy.deepcopy(SAMPLES["00881"])

    def fake(url, params, timeout):
        calls.append(params["SearchDate"])
        if url.endswith("GetETFAssets"):
            if params["SearchDate"] <= "2026-12-21":  # Sat 12/26, Sun 12/27... answered only <= Mon
                return _Resp(200, sample["assets"])
            return _Resp(200, {"result": {"preDate": None}, "returnCode": "4005"})
        return _Resp(200, sample["stocks"])

    monkeypatch.setattr(fetch_mod, "_cathay_get", fake)
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 27))  # Sunday
    out = fetch_mod.fetch_cathay_holdings(cfg, cfg.etf("00881"), tmp_path / "r.json")
    assert json.loads(out.read_text(encoding="utf-8"))["snapshot_date"] == "2026-12-21"
    assert calls[:2] == ["2026-12-27", "2026-12-26"]


def test_share_unit_guard_rejects_thousand_fold_error(monkeypatch, tmp_path):
    cfg = load_config(ROOT)
    bad = copy.deepcopy(SAMPLES["00881"])
    for row in bad["stocks"]["result"]:  # pretend API switched to 張 (shares / 1000)
        row["volumn"] = f"{int(row['volumn'].replace(',', '')) // 1000:,}"
    monkeypatch.setattr(fetch_mod, "_cathay_get", _serve(bad))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    with pytest.raises(fetch_mod.FetchError, match="share-unit sanity"):
        fetch_mod.fetch_cathay_holdings(cfg, cfg.etf("00881"), tmp_path / "r.json")


def test_share_units_consistent_with_nav_for_all_three():
    # implied price = weight% * NAV / shares must look like TWD stock prices for every fund
    for ticker, sample in SAMPLES.items():
        nav = int(sample["assets"]["result"]["fundNav"].replace(",", ""))
        rows = [
            {"shares": int(r["volumn"].replace(",", "")), "weight_pct": float(r["weights"])}
            for r in sample["stocks"]["result"]
        ]
        fetch_mod.check_cathay_share_units(rows, nav, ticker)  # must not raise
        tsmc = [r for r in sample["stocks"]["result"] if r["stockCode"] == "2330"]
        if tsmc:
            r = tsmc[0]
            price = float(r["weights"]) / 100 * nav / int(r["volumn"].replace(",", ""))
            assert 1500 < price < 3500


class _Boom:
    def __init__(self, status):
        self.status = status
        self.calls = 0

    def __call__(self, url, params, timeout):
        self.calls += 1
        return _Resp(self.status, text="<HTML><TITLE>Access Denied</TITLE></HTML>")


def test_cwapi_403_fails_fast_with_clear_message(monkeypatch, tmp_path):
    cfg = load_config(ROOT)
    boom = _Boom(403)
    monkeypatch.setattr(fetch_mod, "_cathay_get", boom)
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    monkeypatch.setattr(fetch_mod.time, "sleep", lambda *_: pytest.fail("must not back off/retry"))
    with pytest.raises(fetch_mod.FetchError) as ei:
        fetch_mod.fetch_cathay_holdings(cfg, cfg.etf("00881"), tmp_path / "x.json")
    msg = str(ei.value)
    assert boom.calls == 1
    assert "Akamai" in msg and "403" in msg and "not retried" in msg and "FundCode=CR" in msg


def test_cwapi_other_http_error_is_generic(monkeypatch, tmp_path):
    cfg = load_config(ROOT)
    monkeypatch.setattr(fetch_mod, "_cathay_get", _Boom(500))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    with pytest.raises(fetch_mod.FetchError) as ei:
        fetch_mod.fetch_cathay_holdings(cfg, cfg.etf("00878"), tmp_path / "x.json")
    assert "HTTP 500" in str(ei.value) and "Akamai" not in str(ei.value)


def _cfg_tmp(tmp_path):
    cfg = load_config(ROOT)
    return dataclasses.replace(
        cfg,
        raw_dir=tmp_path / "raw",
        snapshots_dir=tmp_path / "snapshots",
        changes_dir=tmp_path / "changes",
    )


def test_fetch_etf_holdings_uses_official_first(monkeypatch, tmp_path):
    cfg = _cfg_tmp(tmp_path)
    monkeypatch.setattr(fetch_mod, "_cathay_get", _serve(SAMPLES["00400A"]))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    monkeypatch.setattr(
        fetch_mod, "fetch_zdsetf_snapshot", lambda *a, **k: pytest.fail("zdsetf must not be tried")
    )
    path, kind = fetch_mod.fetch_etf_holdings(cfg, cfg.etf("00400A"))
    assert kind == "cathay" and path.name.endswith("_cathay.json")


def test_zdsetf_fallback_when_cwapi_fails(monkeypatch, tmp_path):
    cfg = _cfg_tmp(tmp_path)
    monkeypatch.setattr(fetch_mod, "_cathay_get", _Boom(403))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))
    seen = []

    def fake_z(cfg_, ticker, dest):
        seen.append(ticker)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("{}", encoding="utf-8")
        return dest

    monkeypatch.setattr(fetch_mod, "fetch_zdsetf_snapshot", fake_z)
    path, kind = fetch_mod.fetch_etf_holdings(cfg, cfg.etf("00400A"))
    assert kind == "zdsetf" and seen == ["00400A"]
    assert "Akamai" in fetch_mod.CATHAY_LAST_ERROR["00400A"]
    with pytest.raises(fetch_mod.FetchError, match="Akamai"):
        fetch_mod.fetch_etf_holdings(cfg, cfg.etf("00400A"), allow_fallback=False)


def test_both_sources_fail_keeps_cwapi_reason(monkeypatch, tmp_path):
    cfg = _cfg_tmp(tmp_path)
    monkeypatch.setattr(fetch_mod, "_cathay_get", _Boom(403))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 21))

    def fail_z(*a, **k):
        raise fetch_mod.FetchError("zdsetf HTTP 404: x")

    monkeypatch.setattr(fetch_mod, "fetch_zdsetf_snapshot", fail_z)
    with pytest.raises(fetch_mod.FetchError) as ei:
        fetch_mod.fetch_etf_holdings(cfg, cfg.etf("00881"))
    assert "Akamai" in str(ei.value) and "zdsetf" in str(ei.value)


def test_stale_zdsetf_fallback_never_overwrites_official_day(monkeypatch, tmp_path):
    cfg = _cfg_tmp(tmp_path)
    etf = cfg.etf("00400A")
    snap_dir = cfg.snapshots_dir / "00400A"
    snap_dir.mkdir(parents=True)
    (snap_dir / "2026-12-10.json").write_text(
        json.dumps({"etf_ticker": "00400A", "as_of_date": "2026-12-10", "source": "cathay",
                    "holdings": []}), encoding="utf-8")
    raw = tmp_path / "z.json"
    raw.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pipe_mod, "fetch_etf_holdings", lambda *a, **k: (raw, "zdsetf"))
    monkeypatch.setattr(
        pipe_mod, "_parse_fetched",
        lambda *a, **k: {"etf_ticker": "00400A", "as_of_date": "2026-12-10", "source": "zdsetf",
                         "holdings": []},
    )
    fetch_mod.CATHAY_LAST_ERROR["00400A"] = "Cathay cwapi Akamai WAF HTTP 403 block (not retried): u"
    with pytest.raises(fetch_mod.FetchError) as ei:
        pipe_mod.process_etf(cfg, etf)
    assert "Akamai" in str(ei.value) and "stale" in str(ei.value)
    assert json.loads((snap_dir / "2026-12-10.json").read_text(encoding="utf-8"))["source"] == "cathay"
