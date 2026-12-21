"""Backfill / re-source Cathay ETF snapshots + change reports from official cwapi.

Usage (from repo root, after pip install -e .):
  python -m tw_etf_pages.cathay_backfill --tickers 00881 00878 00400A \
      --start 2026-12-11 --end 2026-12-21 [--rewrite-history]

* Every weekday in [start, end] that cwapi has holdings for is archived (others skipped).
* --rewrite-history also re-sources already archived days before --start from cwapi so the
  unit of shares is consistent (old 00881/00878 snapshots used weight*1e6 synthetic shares).
* Change reports are then recomputed in chronological order for all affected days.
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import date, timedelta

from .compare import compare_snapshots, list_snapshot_dates, save_change_report, save_snapshot
from .config import AppConfig, load_config
from .fetch import FetchError, fetch_cathay_holdings
from .parse import parse_cathay_weights
from .utils import read_json

logger = logging.getLogger(__name__)


def _weekdays(start: date, end: date) -> list[date]:
    out = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def backfill_ticker(
    cfg: AppConfig,
    ticker: str,
    start: date,
    end: date,
    *,
    rewrite_history: bool = False,
    pause_sec: float = 0.3,
) -> dict[str, list[str]]:
    etf = cfg.etf(ticker)
    existing = list_snapshot_dates(cfg.snapshots_dir, ticker)
    targets = set(_weekdays(start, end))
    if rewrite_history:
        targets |= {d for d in existing if d < start}
    done: list[str] = []
    skipped: list[str] = []
    for d in sorted(targets):
        raw = cfg.raw_dir / ticker / f"{ticker}_{d.isoformat()}_cathay.json"
        try:
            fetch_cathay_holdings(cfg, etf, raw, as_of=d)
        except FetchError as exc:
            skipped.append(f"{d}: {exc}")
            time.sleep(pause_sec)
            continue
        snap = parse_cathay_weights(raw, ticker, cfg.placeholder)
        if snap["as_of_date"] != d.isoformat():
            skipped.append(f"{d}: as_of mismatch {snap['as_of_date']}")
            continue
        save_snapshot(cfg, snap)
        done.append(d.isoformat())
        time.sleep(pause_sec)
    # Recompute change reports chronologically from the first re-sourced day on.
    changed: list[str] = []
    if done:
        first = date.fromisoformat(done[0])
        dates = list_snapshot_dates(cfg.snapshots_dir, ticker)
        for i, d in enumerate(dates):
            if d < first or i == 0:
                continue
            prev = read_json(cfg.snapshots_dir / ticker / f"{dates[i - 1].isoformat()}.json")
            curr = read_json(cfg.snapshots_dir / ticker / f"{d.isoformat()}.json")
            save_change_report(cfg, compare_snapshots(prev, curr, cfg))
            changed.append(d.isoformat())
    return {"snapshots": done, "skipped": skipped, "changes": changed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tw_etf_pages.cathay_backfill")
    ap.add_argument("--tickers", nargs="+", default=["00881", "00878", "00400A"])
    ap.add_argument("--start", type=date.fromisoformat, required=True)
    ap.add_argument("--end", type=date.fromisoformat, required=True)
    ap.add_argument("--rewrite-history", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    for t in args.tickers:
        res = backfill_ticker(
            cfg, t, args.start, args.end, rewrite_history=args.rewrite_history
        )
        print(
            f"{t}: snapshots={len(res['snapshots'])} "
            f"({res['snapshots'][:1]}..{res['snapshots'][-1:]}) changes={len(res['changes'])}"
        )
        for s in res["skipped"]:
            print(f"  skipped {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
