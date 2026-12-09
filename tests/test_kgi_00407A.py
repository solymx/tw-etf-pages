"""Minimal tests: config loads 00407A; parse_kgi on saved sample."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tw_etf_pages.config import load_config
from tw_etf_pages.parse import parse_kgi_holdings


def test_config_loads_00407A_kgi():
    cfg = load_config(ROOT)
    etf = cfg.etf("00407A")
    assert etf.name == "主動凱基台灣"
    assert etf.issuer == "kgi"
    assert etf.fund_code == "J024"
    assert "kgifund.com.tw" in etf.source_page
    assert "J024" in etf.source_page


def test_parse_kgi_00407A_sample():
    cfg = load_config(ROOT)
    path = ROOT / "samples" / "kgi_00407A_holdings.json"
    assert path.is_file(), "missing samples/kgi_00407A_holdings.json"
    snap = parse_kgi_holdings(path, "00407A", cfg.placeholder)
    assert snap["etf_ticker"] == "00407A"
    assert snap["source"] == "kgi"
    assert snap["as_of_date"] == "2026-12-09"
    assert snap["holdings_count"] == 50
    codes = {h["stock_code"] for h in snap["holdings"]}
    assert "2330" in codes
    assert all(isinstance(h["weight_pct"], float) for h in snap["holdings"])
    top = max(snap["holdings"], key=lambda h: h["weight_pct"])
    assert top["stock_code"] == "2330"
    assert top["shares"] > 0
    meta = snap.get("meta") or {}
    assert "kgifund.com.tw" in str(meta.get("source_url") or meta.get("api_url") or "")


if __name__ == "__main__":
    test_config_loads_00407A_kgi()
    test_parse_kgi_00407A_sample()
    print("OK")
