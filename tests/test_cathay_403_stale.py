"""Stale-data notice rendering (Cathay cwapi 403 handling lives in test_cathay_official.py)."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tw_etf_pages.config import load_config
from tw_etf_pages.render import compute_stale_info, render_site


def test_compute_stale_info_thresholds_and_outlier():
    dates = {
        "A": "2026-12-18", "B": "2026-12-18", "C": "2026-12-18",
        "D": "2026-12-17",  # 1 day lag: fine
        "E": "2026-12-13",  # exactly 5 days: stale
        "F": "2026-12-10",  # 8 days: stale
        "G": "2026-12-31",  # future outlier must not skew the median
        "H": None,
    }
    ref, stale = compute_stale_info(dates)
    assert ref == "2026-12-18"
    assert set(stale) == {"E", "F"}
    assert stale["F"]["lag_days"] == 8 and stale["F"]["as_of_date"] == "2026-12-10"
    # Weekend gap (Fri vs Mon = 3 days) must not trigger
    ref2, stale2 = compute_stale_info({"A": "2026-12-21", "B": "2026-12-21", "C": "2026-12-18"})
    assert ref2 == "2026-12-21" and stale2 == {}
    assert compute_stale_info({}) == (None, {})


def _write_snapshot(root: Path, ticker: str, as_of: str) -> None:
    d = root / "data" / "snapshots" / ticker
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{as_of}.json").write_text(
        json.dumps(
            {
                "etf_ticker": ticker,
                "as_of_date": as_of,
                "source": "test",
                "fetched_at": f"{as_of}T18:00:00+08:00",
                "raw_file": f"{ticker}_{as_of}.json",
                "raw_file_hash": "0123456789abcdef0123456789abcdef",
                "holdings_count": 1,
                "placeholder_count": 0,
                "meta": {},
                "holdings": [
                    {"stock_code": "2330", "stock_name": "台積電", "shares": 1000000,
                     "weight_pct": 10.0, "is_placeholder": False}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_render_shows_stale_notice_only_for_lagging_etf(tmp_path):
    base = load_config(ROOT)
    etfs = [base.etf("00881"), base.etf("00981A"), base.etf("00400A")]
    fresh = {"00981A": "2026-12-21", "00400A": "2026-12-21"}
    _write_snapshot(tmp_path, "00881", "2026-12-10")
    for t, d in fresh.items():
        _write_snapshot(tmp_path, t, d)
    cfg = dataclasses.replace(
        base,
        root=tmp_path,
        etfs=etfs,
        snapshots_dir=tmp_path / "data" / "snapshots",
        changes_dir=tmp_path / "data" / "changes",
        raw_dir=tmp_path / "data" / "raw",
        site_dir=tmp_path / "site",
    )
    render_site(cfg)
    site = tmp_path / "site"
    stale_page = (site / "00881.html").read_text(encoding="utf-8")
    assert "data-stale-notice" in stale_page
    assert "資料日落後" in stale_page and "停在 <strong>2026-12-10</strong>" in stale_page
    assert "11 天" in stale_page
    for t in fresh:
        page = (site / f"{t}.html").read_text(encoding="utf-8")
        assert "data-stale-notice" not in page and "資料日落後" not in page
    index = (site / "index.html").read_text(encoding="utf-8")
    assert "data-stale-summary" in index
    assert index.count("data-stale-badge") == 1
    assert 'href="00881.html">00881' in index
