"""Chart-ready public stock snapshots with explicit coverage and freshness metadata."""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

from argus.collectors.equity import FOCUS_SYMBOLS
from argus.collectors.us_equity import DIRECTORY_SOURCE_ID, SOURCE_ID as BULK_SOURCE_ID
from argus.collectors.us_equity import STOOQ_COVERAGE_NOTE

FOCUS_HISTORY_POINTS = 300
BROAD_HISTORY_POINTS = 61
STALE_AFTER_DAYS = 5

_SOURCE_ORDER = "CASE b.source WHEN 'yfinance' THEN 0 WHEN 'stooq' THEN 1 ELSE 2 END"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _generated_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def is_stale(last_ts: datetime | None, generated_at: str) -> bool:
    if last_ts is None:
        return True
    return _generated_datetime(generated_at) - last_ts > timedelta(days=STALE_AFTER_DAYS)


def percent_change(closes: list[float], periods: int) -> float | None:
    if len(closes) <= periods or closes[-periods - 1] <= 0:
        return None
    return round((closes[-1] / closes[-periods - 1] - 1) * 100, 4)


def trend_metrics(bars: list[dict]) -> dict:
    """Compute trailing trading-day metrics from chronological daily bars."""
    closes = [bar["close"] for bar in bars if bar.get("close") is not None]
    result = {
        "change_1d_pct": percent_change(closes, 1),
        "change_5d_pct": percent_change(closes, 5),
        "change_20d_pct": percent_change(closes, 20),
        "change_60d_pct": percent_change(closes, 60),
        "sma_20": round(sum(closes[-20:]) / 20, 6) if len(closes) >= 20 else None,
        "sma_50": round(sum(closes[-50:]) / 50, 6) if len(closes) >= 50 else None,
        "trend": None,
    }
    if len(closes) >= 50:
        if closes[-1] > result["sma_20"] > result["sma_50"]:
            result["trend"] = "up"
        elif closes[-1] < result["sma_20"] < result["sma_50"]:
            result["trend"] = "down"
        else:
            result["trend"] = "mixed"
    return result


def focus_payload(
    symbol: str,
    name: str,
    asset_class: str,
    bars: list[dict],
    generated_at: str,
) -> dict:
    last_ts = bars[-1]["ts"] if bars else None
    sources = Counter(bar["source"] for bar in bars)
    return {
        "symbol": symbol,
        "name": name or symbol,
        "asset_class": asset_class,
        "interval": "1d",
        "generated_at": generated_at,
        "adjustment": {
            "yfinance": "auto_adjust=True",
            "stooq": "as published by Stooq (fallback)",
            "stooq_bulk": "as published by Stooq bulk archive",
        },
        "points": len(bars),
        "history_start": _iso(bars[0]["ts"]) if bars else None,
        "last_ts": _iso(last_ts),
        "stale": is_stale(last_ts, generated_at),
        "source_counts": dict(sorted(sources.items())),
        "bars": [
            {
                "ts": _iso(bar["ts"]),
                "open": bar.get("open"),
                "high": bar.get("high"),
                "low": bar.get("low"),
                "close": bar["close"],
                "volume": bar.get("volume"),
                "source": bar["source"],
            }
            for bar in bars
        ],
    }


def broad_row(symbol: str, name: str, asset_class: str, bars: list[dict], generated_at: str) -> dict:
    latest = bars[-1]
    volumes = [bar["volume"] for bar in bars[-20:] if bar.get("volume") is not None]
    return {
        "symbol": symbol,
        "name": name or symbol,
        "asset_class": asset_class,
        "exchange": "US",
        "last_ts": _iso(latest["ts"]),
        "open": latest.get("open"),
        "high": latest.get("high"),
        "low": latest.get("low"),
        "close": latest["close"],
        "volume": latest.get("volume"),
        "avg_volume_20": round(sum(volumes) / len(volumes), 2) if volumes else None,
        "source": latest["source"],
        "history_points": len(bars),
        "stale": is_stale(latest["ts"], generated_at),
        **trend_metrics(bars),
    }


def _bar_select(symbols: tuple[str, ...] | None, history_limit: int):
    symbol_filter = ""
    params = {"history_limit": history_limit}
    if symbols is not None:
        placeholders = ",".join(f":symbol_{i}" for i in range(len(symbols)))
        symbol_filter = f"and a.symbol in ({placeholders})"
        params.update({f"symbol_{i}": symbol for i, symbol in enumerate(symbols)})
    query = text(
        f"""
        with us_assets as (
            select asset_id, symbol, name, asset_class
            from assets a
            where a.asset_class = 'equity' and a.exchange = 'US' {symbol_filter}
        ), deduplicated as (
            select b.asset_id, b.ts, b.open, b.high, b.low, b.close, b.volume, b.source,
                   row_number() over (
                       partition by b.asset_id, b.ts
                       order by {_SOURCE_ORDER}, b.collected_at desc
                   ) source_rn
            from market_bars b join us_assets a on a.asset_id = b.asset_id
        ), ranked as (
            select d.*, row_number() over (partition by d.asset_id order by d.ts desc) history_rn
            from deduplicated d where d.source_rn = 1
        )
        select a.symbol, a.name, a.asset_class,
               r.ts, r.open, r.high, r.low, r.close, r.volume, r.source
        from ranked r join us_assets a on a.asset_id = r.asset_id
        where r.history_rn <= :history_limit
        order by a.symbol, r.ts desc
        """
    )
    return query, params


def _query_bars(session, symbols: tuple[str, ...] | None, history_limit: int) -> dict[str, dict]:
    query, params = _bar_select(symbols, history_limit)
    grouped = {}
    for symbol, name, asset_class, ts, open_, high, low, close, volume, source in session.execute(
        query, params
    ):
        item = grouped.setdefault(
            symbol, {"name": name, "asset_class": asset_class, "bars": []}
        )
        item["bars"].append(
            {
                "ts": ts,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "source": source,
            }
        )
    for item in grouped.values():
        item["bars"].reverse()
    return grouped


def _bulk_collection_status(session) -> dict:
    row = session.execute(
        text(
            "select status, checked_at, coverage from source_health "
            "where source_id = :source_id order by checked_at desc limit 1"
        ),
        {"source_id": BULK_SOURCE_ID},
    ).one_or_none()
    if row is None:
        return {
            "status": "not_run",
            "checked_at": None,
            "scope": STOOQ_COVERAGE_NOTE,
            "all_us_complete": False,
        }
    allowed = (
        "scope",
        "all_us_complete",
        "archive_symbols",
        "symbols_with_recent_rows",
        "archive_files",
        "rows_seen",
        "malformed_rows",
        "incremental",
        "bootstrap_lookback_days",
        "inserted_bars",
        "skipped_existing",
        "latest_bar_date",
        "truncated",
        "truncation_reason",
        "max_rows",
        "max_seconds",
        "cache_stale",
        "archive_not_modified",
    )
    coverage = {key: value for key, value in (row.coverage or {}).items() if key in allowed}
    return {
        "status": row.status,
        "checked_at": _iso(row.checked_at),
        "scope": STOOQ_COVERAGE_NOTE,
        "all_us_complete": False,
        **coverage,
    }


def _directory_collection_status(session) -> dict:
    row = session.execute(
        text(
            "select status, checked_at, coverage from source_health "
            "where source_id = :source_id order by checked_at desc limit 1"
        ),
        {"source_id": DIRECTORY_SOURCE_ID},
    ).one_or_none()
    if row is None:
        return {"status": "not_run", "listed_symbols": None, "with_prices": 0}
    return {
        "status": row.status,
        "checked_at": _iso(row.checked_at),
        **{key: value for key, value in (row.coverage or {}).items() if key in {
            "all_us_complete", "listed_symbols", "with_prices", "attempted", "succeeded",
            "failed", "inserted_bars", "latest_run_at", "scope",
        }},
    }


def build_snapshot(session, generated_at: str) -> dict:
    focus_rows = _query_bars(session, FOCUS_SYMBOLS + ("SPY",), FOCUS_HISTORY_POINTS)
    focus = {}
    for symbol in FOCUS_SYMBOLS:
        item = focus_rows.get(symbol, {"name": symbol, "asset_class": "equity", "bars": []})
        focus[symbol] = focus_payload(
            symbol, item["name"], item["asset_class"], item["bars"], generated_at
        )

    broad_items = _query_bars(session, None, BROAD_HISTORY_POINTS)
    broad_rows = [
        broad_row(symbol, item["name"], item["asset_class"], item["bars"], generated_at)
        for symbol, item in sorted(broad_items.items())
    ]
    collection = _bulk_collection_status(session)
    directory = _directory_collection_status(session)
    broad_coverage = {
        "scope": "All US equity/ETF symbols currently collected by ARGUS; see bulk collection status.",
        "is_complete_us_market": False,
        "expected_symbols": directory.get("listed_symbols"),
        "missing_symbols": (
            max(directory["listed_symbols"] - directory.get("with_prices", 0), 0)
            if directory.get("listed_symbols") is not None else None
        ),
        "coverage_note": (
            "No authoritative all-US denominator is available here. Absence and delisting coverage "
            "are unknown; focus symbols alone must not be interpreted as the broad market."
        ),
        "rows": len(broad_rows),
        "stale_rows": sum(row["stale"] for row in broad_rows),
        "collection": collection,
        "listed_directory": directory,
    }
    focus_index = {
        "generated_at": generated_at,
        "interval": "1d",
        "history_limit": FOCUS_HISTORY_POINTS,
        "symbols": [
            {
                "symbol": symbol,
                "name": focus[symbol]["name"],
                "url": f"focus/{symbol}.json",
                "points": focus[symbol]["points"],
                "history_start": focus[symbol]["history_start"],
                "last_ts": focus[symbol]["last_ts"],
                "stale": focus[symbol]["stale"],
                "missing": focus[symbol]["points"] == 0,
                "source_counts": focus[symbol]["source_counts"],
            }
            for symbol in FOCUS_SYMBOLS
        ],
    }
    broad_sources = Counter(row["source"] for row in broad_rows)
    focus_sources = Counter()
    for payload in focus.values():
        focus_sources.update(payload["source_counts"])
    manifest = {
        "generated_at": generated_at,
        "site": "Wenxuan Xu Stock",
        "base_path": "data/stock",
        "stale_after_days": STALE_AFTER_DAYS,
        "files": {
            "manifest": "manifest.json",
            "frontend_focus": "focus.json",
            "frontend_universe": "universe.json",
            "focus_index": "focus/index.json",
            "broad_us": "broad_us.json",
            "focus_history": {symbol: f"focus/{symbol}.json" for symbol in FOCUS_SYMBOLS},
        },
        "focus": {
            "expected": len(FOCUS_SYMBOLS),
            "available": sum(payload["points"] > 0 for payload in focus.values()),
            "history_limit": FOCUS_HISTORY_POINTS,
        },
        "broad_us": broad_coverage,
        "stale": {
            "focus": [symbol for symbol, payload in focus.items() if payload["stale"]],
            "broad_us_count": broad_coverage["stale_rows"],
        },
        "missing": {
            "focus": [symbol for symbol, payload in focus.items() if not payload["points"]],
            "broad_us": broad_coverage["missing_symbols"],
            "broad_us_note": "NASDAQ Trader directory denominator; symbols without chart bars remain unpublished rather than fabricated.",
        },
        "source_counts": {
            "focus_history_bars": dict(sorted(focus_sources.items())),
            "broad_us_latest_rows": dict(sorted(broad_sources.items())),
        },
    }
    spy_item = focus_rows.get("SPY", {"name": "SPDR S&P 500 ETF", "asset_class": "equity", "bars": []})
    spy = focus_payload("SPY", spy_item["name"], spy_item["asset_class"], spy_item["bars"], generated_at)
    frontend_focus = {
        "generated_at": generated_at,
        "symbols": [
            {
                **payload,
                "exchange": "US",
                "currency": "USD",
                "source": payload["bars"][-1]["source"] if payload["bars"] else None,
            }
            for payload in focus.values()
        ],
        "baseline": {
            **spy,
            "exchange": "US",
            "currency": "USD",
            "source": spy["bars"][-1]["source"] if spy["bars"] else None,
        },
    }
    trend_names = {"up": "uptrend", "down": "downtrend", "mixed": "mixed"}
    frontend_universe = {
        "generated_at": generated_at,
        "as_of": max((row["last_ts"] for row in broad_rows if row["last_ts"]), default=None),
        "rows": [
            {
                "symbol": row["symbol"],
                "name": row["name"],
                "close": row["close"],
                "change_1d": None if row["change_1d_pct"] is None else row["change_1d_pct"] / 100,
                "change_20d": None if row["change_20d_pct"] is None else row["change_20d_pct"] / 100,
                "avg_volume_20": row["avg_volume_20"],
                "trend": trend_names.get(row["trend"], "unknown"),
                "as_of": row["last_ts"],
                "spark": [bar["close"] for bar in broad_items[row["symbol"]]["bars"]],
            }
            for row in broad_rows
        ],
        "coverage": {
            "total": directory.get("listed_symbols") or collection.get("archive_symbols"),
            "label": f"ARGUS 已發布 {len(broad_rows):,} 檔美股／ETF；上市名錄分母 {directory.get('listed_symbols') or '待取得'}",
            "note": (
                f"NASDAQ Trader 上市名錄共 {directory.get('listed_symbols')} 檔；目前 {len(broad_rows)} 檔有行情。"
                "其餘因供應端限制尚缺走勢，未以假資料補齊。"
                if directory.get("listed_symbols") is not None else
                "資料覆蓋 Stooq 與 ARGUS 既有標的；上市名錄分母尚未取得，不宣稱涵蓋所有美股。"
            ),
            "is_complete_us_market": False,
            "collection": collection,
        },
    }
    return {
        "focus": focus,
        "frontend_focus": frontend_focus,
        "frontend_universe": frontend_universe,
        "focus_index": focus_index,
        "broad_us": {
            "generated_at": generated_at,
            "interval": "1d",
            "coverage": broad_coverage,
            "rows": broad_rows,
        },
        "manifest": manifest,
    }


def _write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str),
        encoding="utf-8",
    )
    temporary.replace(path)


def write_snapshot(stock_dir: Path, snapshot: dict) -> int:
    """Write only explicit public fields; no database objects or connection settings."""
    (stock_dir / "focus").mkdir(parents=True, exist_ok=True)
    count = 0
    for symbol, payload in snapshot["focus"].items():
        _write_json(stock_dir / "focus" / f"{symbol}.json", payload)
        count += 1
    for relative, key in (
        ("focus.json", "frontend_focus"),
        ("universe.json", "frontend_universe"),
        ("focus/index.json", "focus_index"),
        ("broad_us.json", "broad_us"),
        ("manifest.json", "manifest"),
    ):
        _write_json(stock_dir / relative, snapshot[key])
        count += 1
    if "outlook" in snapshot:
        _write_json(stock_dir / "outlook.json", snapshot["outlook"])
        count += 1
    return count
