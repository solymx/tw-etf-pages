"""Minimal tests: config loads 00404A; parse_zdsetf on saved AB sample."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tw_etf_pages.config import load_config
from tw_etf_pages.parse import parse_zdsetf_snapshot


def test_config_loads_00404A_ab():
    cfg = load_config(ROOT)
    etf = cfg.etf("00404A")
    assert etf.name == "主動聯博動能50"
    assert etf.issuer == "ab"
    assert etf.fund_code == "00404A"
    assert "abfunds.com.tw" in etf.source_page


def test_parse_zdsetf_00404A_sample():
    cfg = load_config(ROOT)
    path = ROOT / "samples" / "zdsetf_00404A_snapshot.json"
    assert path.is_file(), "missing samples/zdsetf_00404A_snapshot.json"
    snap = parse_zdsetf_snapshot(path, "00404A", cfg.placeholder)
    assert snap["etf_ticker"] == "00404A"
    assert snap["source"] == "zdsetf"
    assert snap["as_of_date"]
    assert snap["holdings_count"] >= 1
    codes = {h["stock_code"] for h in snap["holdings"]}
    assert codes
    meta = snap.get("meta") or {}
    assert "abfunds.com.tw" in str(meta.get("source_url") or "")


if __name__ == "__main__":
    test_config_loads_00404A_ab()
    test_parse_zdsetf_00404A_sample()
    print("OK")
