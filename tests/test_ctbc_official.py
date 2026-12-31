
"""CTBC official PCF: full holdings, date alignment, catch-up and fallback."""

from __future__ import annotations

import copy
import dataclasses
import json
from datetime import date
from pathlib import Path

import pytest

from tw_etf_pages import ctbc_holdings as ctbc
from tw_etf_pages import fetch as fetch_mod
from tw_etf_pages import pipeline as pipe_mod
from tw_etf_pages.config import load_config
from tw_etf_pages.utils import write_json

ROOT = Path(__file__).resolve().parents[1]
FIDS = {"00406A": "E0038", "00995A": "E0036"}


def sample(ticker, day="2026-12-29", nav=None):
    b = json.loads((ROOT / "samples" / f"ctbc_pcf_{ticker}.json").read_text(encoding="utf-8"))
    b["Data"][0]["公告日"] = day.replace("-", "/")
    if nav:
        b["Data"][0]["淨值日期"] = nav
    return b


class FakeClient:
    def __init__(self):
        self.data = {}
        self.portfolio = "2026/12/28"
        self.fail = False
        self.calls = []

    def _post(self, ep, body):
        assert ep == "etf/Buyback"
        self.calls.append((body["FID"], body["StartDate"]))
        if self.fail:
            raise ctbc.CtbcHoldingsError("CTBC etf/Buyback: HTTP 403")
        return copy.deepcopy(self.data.get((body["FID"], body["StartDate"]), {"Data": [], "Detail": []}))

    def holding_weight(self, fid, d):
        return {"FundAssets": [{"資料日期": self.portfolio}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    base = load_config(ROOT)
    cfg = dataclasses.replace(
        base,
        root=tmp_path,
        snapshots_dir=tmp_path / "data/snapshots",
        changes_dir=tmp_path / "data/changes",
        raw_dir=tmp_path / "data/raw",
        site_dir=tmp_path / "site",
    )
    fake = FakeClient()
    monkeypatch.setattr(ctbc, "_client", lambda cfg: (fake, FIDS))
    monkeypatch.setattr(ctbc, "today_taipei", lambda: date(2026, 12, 31))
    monkeypatch.setattr(fetch_mod, "today_taipei", lambda: date(2026, 12, 31))
    return cfg, fake


def put_initial(cfg, ticker):
    b = sample(ticker)
    rows = next(g["Data"] for g in b["Detail"] if g["Code"] == "STOCK")
    holdings = [
        {
            "stock_code": r["code_"].strip(),
            "stock_name": "舊名稱" + r["code_"].strip(),
            "shares": int(float(r["qty_"].replace(",", ""))),
            "weight_pct": float(r["weights_"]),
            "is_placeholder": False,
            "market_value": float(r["amount_"].replace(",", "")),
        }
        for r in rows
    ]
    snap = {"etf_ticker": ticker, "as_of_date": "2026-12-29", "source": "zdsetf", "holdings": holdings}
    p = cfg.snapshots_dir / ticker / "2026-12-29.json"
    write_json(p, snap)
    return p, p.read_bytes()


@pytest.mark.parametrize("ticker", ["00406A", "00995A"])
def test_parse_full_official_pcf(ticker, tmp_path):
    cfg = load_config(ROOT)
    b = sample(ticker)
    p = tmp_path / "raw.json"
    write_json(p, {"ticker": ticker, "snapshot_date": "2026-12-29", "nav_date": "2026-12-28", "Detail": b["Detail"]})
    snap = ctbc.parse_ctbc_pcf(p, ticker, cfg.placeholder)
    rows = next(g["Data"] for g in b["Detail"] if g["Code"] == "STOCK")
    assert len(snap["holdings"]) == len(rows) == 58
    assert snap["source"] == "ctbc"
    assert snap["as_of_date"] == "2026-12-29"
    for h, r in zip(snap["holdings"], rows):
        assert h["stock_code"] == r["code_"].strip()
        assert h["shares"] == float(r["qty_"].replace(",", ""))
        assert h["weight_pct"] == float(r["weights_"])
    assert "TX" not in {h["stock_code"] for h in snap["holdings"]}


@pytest.mark.parametrize("kind", ["empty", "truncated", "duplicate", "missing_weight", "units"])
def test_reject_invalid_or_incomplete_data(kind, tmp_path):
    b = sample("00406A")
    g = next(g for g in b["Detail"] if g["Code"] == "STOCK")
    if kind == "empty":
        g["Data"] = []
    elif kind == "truncated":
        g["Data"] = g["Data"][:10]
    elif kind == "duplicate":
        g["Data"].append(copy.deepcopy(g["Data"][0]))
    elif kind == "missing_weight":
        g["Data"][0]["weights_"] = ""
    elif kind == "units":
        g["Data"][0]["qty_"] = "8279"
    p = tmp_path / "bad.json"
    write_json(p, {"ticker": "00406A", "snapshot_date": "2026-12-29", "Detail": b["Detail"]})
    with pytest.raises(ctbc.CtbcHoldingsError):
        ctbc.parse_ctbc_pcf(p, "00406A", load_config(ROOT).placeholder)


@pytest.mark.parametrize("ticker", ["00406A", "00995A"])
def test_catchup_preserves_history_and_advances_to_published_next_day(env, ticker):
    cfg, fake = env
    fid = FIDS[ticker]
    initial, before = put_initial(cfg, ticker)
    fake.data[(fid, "2026-12-29")] = sample(ticker)
    fake.data[(fid, "2026-12-30")] = sample(ticker, "2026-12-30", "2026/12/29")
    fake.data[(fid, "2026-12-31")] = sample(ticker, "2026-12-31", "2026/12/30")
    fake.data[(fid, "2027-01-04")] = sample(ticker, "2027-01-04", "2026/12/31")
    fake.portfolio = "2026/12/31"

    result = pipe_mod.process_etf(cfg, cfg.etf(ticker))
    assert result["snapshot"]["as_of_date"] == "2027-01-04"
    assert initial.read_bytes() == before
    assert sorted(p.stem for p in (cfg.snapshots_dir / ticker).glob("*.json")) == [
        "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"
    ]
    for day, prev in [("2026-12-30", "2026-12-29"), ("2026-12-31", "2026-12-30"), ("2027-01-04", "2026-12-31")]:
        report = json.loads((cfg.changes_dir / ticker / f"{day}.json").read_text())
        assert report["prev_as_of_date"] == prev
    assert result["snapshot"]["holdings"][0]["stock_name"] == "舊名稱2330"

    saved = {p: p.read_bytes() for p in (cfg.root / "data").rglob("*.json") if "raw" not in p.parts}
    pipe_mod.process_etf(cfg, cfg.etf(ticker))
    assert saved == {p: p.read_bytes() for p in (cfg.root / "data").rglob("*.json") if "raw" not in p.parts}


def test_uses_today_when_next_day_not_published(env):
    cfg, fake = env
    ticker = "00406A"
    fake.data[("E0038", "2026-12-31")] = sample(ticker, "2026-12-31", "2026/12/30")
    fake.portfolio = "2026/12/30"
    path, kind = fetch_mod.fetch_etf_holdings(cfg, cfg.etf(ticker))
    assert kind == "ctbc"
    assert pipe_mod._parse_fetched(cfg, cfg.etf(ticker), path, kind)["as_of_date"] == "2026-12-31"
    assert fake.calls == [("E0038", "2026-12-31")]


def test_mismatched_date_is_rejected(env):
    cfg, fake = env
    fake.data[("E0038", "2026-12-31")] = sample("00406A", "2026-12-30")
    with pytest.raises(fetch_mod.FetchError, match="requested"):
        pipe_mod.process_etf(cfg, cfg.etf("00406A"), allow_fallback=False)


def _mirror(monkeypatch, day):
    def fetch(cfg, ticker, dest):
        b = sample(ticker)
        rows = next(g["Data"] for g in b["Detail"] if g["Code"] == "STOCK")
        write_json(dest, {
            "snapshot_date": day,
            "holdings": [{
                "stock_code": r["code_"],
                "stock_name": r["name_"],
                "shares": r["qty_"],
                "weight_pct": r["weights_"],
            } for r in rows],
        })
        return dest
    monkeypatch.setattr(fetch_mod, "fetch_zdsetf_snapshot", fetch)


@pytest.mark.parametrize("day", ["2026-12-28", "2026-12-29"])
def test_stale_fallback_records_error_and_preserves_history(env, monkeypatch, day):
    cfg, fake = env
    initial, before = put_initial(cfg, "00406A")
    fake.fail = True
    _mirror(monkeypatch, day)
    with pytest.raises(fetch_mod.FetchError, match="stale"):
        pipe_mod.process_etf(cfg, cfg.etf("00406A"))
    assert initial.read_bytes() == before
    assert len(list(initial.parent.glob("*.json"))) == 1


def test_newer_fallback_is_saved_but_official_failure_is_reported(env, monkeypatch):
    cfg, fake = env
    initial, before = put_initial(cfg, "00406A")
    fake.fail = True
    _mirror(monkeypatch, "2026-12-30")
    with pytest.raises(fetch_mod.FetchError, match="HTTP 403"):
        pipe_mod.process_etf(cfg, cfg.etf("00406A"))
    assert initial.read_bytes() == before
    snap = json.loads((cfg.snapshots_dir / "00406A/2026-12-30.json").read_text())
    assert snap["source"] == "zdsetf"


def test_silent_staleness_is_reported(env):
    cfg, _ = env
    put_initial(cfg, "00406A")
    put_initial(cfg, "00995A")
    for e in cfg.etfs:
        if e.issuer != "ctbc" and e.ticker.endswith("A"):
            write_json(cfg.snapshots_dir / e.ticker / "2026-12-31.json", {"holdings": []})
    errors = ctbc.stale_ctbc_errors(cfg)
    assert len(errors) == 2
    assert all("stale" in e for e in errors)

    for t in ["00406A", "00995A"]:
        write_json(cfg.snapshots_dir / t / "2026-12-30.json", {"holdings": []})
    assert ctbc.stale_ctbc_errors(cfg) == []
