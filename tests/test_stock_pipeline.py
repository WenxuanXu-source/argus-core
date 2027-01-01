import json
import zipfile
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from sqlalchemy.dialects import postgresql

from argus.api.admin import ALLOWED_JOBS
from argus.collectors import equity, us_equity
from argus.collectors.base import CollectError
from argus.collectors.equity import FOCUS_SYMBOLS, SYMBOLS
from argus.collectors.us_equity import ParseStats, iter_stooq_bars
from argus.publish import engine, stock
from argus.scheduler import jobs

GENERATED_AT = "2026-12-30T12:00:00+00:00"


def _bars(closes, source="yfinance"):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "ts": start + timedelta(days=index),
            "open": close - 0.5,
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "volume": 1000 + index,
            "source": source,
        }
        for index, close in enumerate(closes)
    ]


def test_focus_symbols_preserve_existing_indices_and_etfs():
    assert set(FOCUS_SYMBOLS) == {
        "SOXL", "INTC", "ASML", "TSLA", "AAPL", "SNDK", "SPCX", "NVDA"
    }
    assert set(FOCUS_SYMBOLS) <= set(SYMBOLS)
    assert {"^GSPC", "^IXIC", "^DJI", "^RUT", "^VIX", "SPY", "QQQ", "IWM"} <= set(SYMBOLS)
    assert len(SYMBOLS) == 16


def test_stooq_zip_parser_streams_recent_ohlcv_and_skips_bad_rows(tmp_path):
    archive = tmp_path / "us.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "data/daily/us/nasdaq stocks/1/aapl.us.txt",
            "<TICKER>,<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<VOL>,<OPENINT>\n"
            "AAPL.US,20240102,000000,1,2,0.5,1.5,100,0\n"
            "AAPL.US,2026-12-29,000000,10,12,9,11,200,0\n"
            "AAPL.US,20261230,000000,11,13,10,,300,0\n",
        )
        zf.writestr(
            "data/daily/us/nyse stocks/msft.us.txt",
            "<TICKER>;<DATE>;<TIME>;<OPEN>;<HIGH>;<LOW>;<CLOSE>;<VOL>;<OPENINT>\n"
            "MSFT.US;20261230;000000;20;22;19;21;400;0\n",
        )
    stats = ParseStats()
    rows = list(
        iter_stooq_bars(
            archive, datetime(2026, 1, 1, tzinfo=timezone.utc), stats
        )
    )
    assert [(row["symbol"], row["close"]) for row in rows] == [("AAPL", 11), ("MSFT", 21)]
    assert rows[0]["open"] == 10
    assert rows[0]["volume"] == 200
    assert rows[0]["ts"] == datetime(2026, 12, 29, tzinfo=timezone.utc)
    assert stats.archive_symbols == {"AAPL", "MSFT"}
    assert stats.recent_symbols == {"AAPL", "MSFT"}
    assert stats.malformed_rows == 1


def test_stooq_parser_rejects_html_verification_response(tmp_path):
    archive = tmp_path / "not-data.zip"
    archive.write_text("<html>JavaScript verification required</html>", encoding="utf-8")
    with pytest.raises(CollectError, match="not a readable ZIP"):
        list(iter_stooq_bars(archive, datetime(2026, 1, 1, tzinfo=timezone.utc), ParseStats()))


def test_trend_metrics_use_trading_day_offsets_and_sma():
    result = stock.trend_metrics(_bars([float(value) for value in range(1, 62)]))
    assert result["change_1d_pct"] == pytest.approx(1.6667)
    assert result["change_5d_pct"] == pytest.approx(8.9286)
    assert result["change_20d_pct"] == pytest.approx(48.7805)
    assert result["change_60d_pct"] == 6000
    assert result["sma_20"] == 51.5
    assert result["sma_50"] == 36.5
    assert result["trend"] == "up"

    insufficient = stock.trend_metrics(_bars([1.0, 2.0, 3.0]))
    assert insufficient["change_20d_pct"] is None
    assert insufficient["sma_50"] is None
    assert insufficient["trend"] is None


def test_focus_payload_and_public_exports_are_honest_about_missing_coverage(tmp_path, monkeypatch):
    focus_bars = _bars([100.0 + index / 10 for index in range(300)])
    focus_bars[-1]["ts"] = datetime(2026, 12, 29, tzinfo=timezone.utc)

    def fake_query(_session, symbols, _limit):
        if symbols is not None:
            return {"AAPL": {"name": "Apple Inc.", "asset_class": "equity", "bars": focus_bars}}
        return {"AAPL": {"name": "Apple Inc.", "asset_class": "equity", "bars": focus_bars[-61:]}}

    monkeypatch.setattr(stock, "_query_bars", fake_query)
    monkeypatch.setattr(
        stock,
        "_bulk_collection_status",
        lambda _session: {"status": "not_run", "all_us_complete": False},
    )
    monkeypatch.setattr(
        stock,
        "_directory_collection_status",
        lambda _session: {"status": "not_run", "listed_symbols": None, "with_prices": 0},
    )
    snapshot = stock.build_snapshot(object(), GENERATED_AT)
    assert stock.write_snapshot(tmp_path / "data" / "stock", snapshot) == 13

    aapl = json.loads((tmp_path / "data/stock/focus/AAPL.json").read_text(encoding="utf-8"))
    assert aapl["points"] == 300
    assert len(aapl["bars"]) == 300
    assert aapl["bars"][-1]["open"] is not None
    assert aapl["stale"] is False
    frontend_focus = json.loads((tmp_path / "data/stock/focus.json").read_text(encoding="utf-8"))
    frontend_universe = json.loads((tmp_path / "data/stock/universe.json").read_text(encoding="utf-8"))
    assert len(frontend_focus["symbols"]) == 8
    assert frontend_focus["baseline"]["symbol"] == "SPY"
    assert frontend_universe["rows"][0]["change_1d"] is not None
    assert len(frontend_universe["rows"][0]["spark"]) == 61
    assert frontend_universe["coverage"]["is_complete_us_market"] is False

    manifest = json.loads((tmp_path / "data/stock/manifest.json").read_text(encoding="utf-8"))
    assert manifest["focus"] == {"expected": 8, "available": 1, "history_limit": 300}
    assert set(manifest["missing"]["focus"]) == set(FOCUS_SYMBOLS) - {"AAPL"}
    assert manifest["broad_us"]["is_complete_us_market"] is False
    assert manifest["broad_us"]["rows"] == 1
    assert manifest["broad_us"]["collection"]["status"] == "not_run"
    assert manifest["source_counts"]["broad_us_latest_rows"] == {"yfinance": 1}
    assert "postgresql" not in json.dumps(snapshot).lower()


def test_bulk_store_batch_maps_symbol_without_leaking_extra_column(monkeypatch):
    class Result:
        rowcount = 1

        def __init__(self, rows=()):
            self.rows = rows

        def __iter__(self):
            return iter(self.rows)

    class Session:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, statement):
            self.calls.append(statement)
            if len(self.calls) == 2:
                return Result([("AAPL", 7)])
            return Result()

        def commit(self):
            return None

    session = Session()
    monkeypatch.setattr(us_equity, "SessionLocal", lambda: session)
    row = {
        "symbol": "AAPL",
        "ts": datetime(2026, 12, 29, tzinfo=timezone.utc),
        "open": 10.0,
        "high": 12.0,
        "low": 9.0,
        "close": 11.0,
        "volume": 200.0,
        "source": "stooq_bulk",
    }
    assert us_equity._store_batch([row]) == 1
    params = session.calls[2].compile(dialect=postgresql.dialect()).params
    assert any(key.startswith("asset_id") and value == 7 for key, value in params.items())
    assert any(key.startswith("close") and value == 11.0 for key, value in params.items())
    assert "symbol" not in params


def test_latest_equity_export_preserves_asset_class():
    rows = [
        ("AAPL", "equity", datetime(2026, 12, 28, tzinfo=timezone.utc), 100.0, 10, "yfinance"),
        ("AAPL", "equity", datetime(2026, 12, 29, tzinfo=timezone.utc), 102.0, 20, "yfinance"),
        ("^GSPC", "index", datetime(2026, 12, 28, tzinfo=timezone.utc), 5000.0, None, "stooq"),
        ("^GSPC", "index", datetime(2026, 12, 29, tzinfo=timezone.utc), 5050.0, None, "stooq"),
    ]

    class Result:
        def all(self):
            return rows

    class Session:
        def execute(self, *_args, **_kwargs):
            return Result()

    exported = engine._latest_bars(Session(), ("equity", "index"))
    assert {row["symbol"]: row["asset_class"] for row in exported} == {
        "AAPL": "equity", "^GSPC": "index"
    }
    assert exported[0]["change_1d_pct"] == 2.0


def test_broad_collector_is_scheduled_and_admin_allowed():
    assert "us_equity" in ALLOWED_JOBS
    assert jobs.run_us_equity in jobs.CATCHUP
    assert "stock_outlook" in ALLOWED_JOBS
    assert jobs.run_stock_outlook in jobs.CATCHUP


def test_intraday_collection_uses_one_batch_and_updates_current_bars(monkeypatch):
    frame = pd.DataFrame(
        {"Open": [100.0], "High": [103.0], "Low": [99.0], "Close": [102.0], "Volume": [1000.0]},
        index=[pd.Timestamp("2027-01-04", tz="UTC")],
    )
    calls = []
    monkeypatch.setattr(equity, "_download_yfinance_batch", lambda symbols: {s: frame for s in symbols})
    monkeypatch.setattr(equity, "upsert_asset", lambda *_args, **_kwargs: 7)
    monkeypatch.setattr(equity, "_store_bars", lambda *_args: 1)
    monkeypatch.setattr(equity, "record_source_health", lambda *args, **kwargs: calls.append((args, kwargs)))

    stats = equity.collect_intraday()

    assert stats == {
        "symbols": 9,
        "succeeded": 9,
        "failed": 0,
        "bars": 9,
        "single_recovered": 0,
        "fallback": 0,
    }
    assert calls[0][0][:2] == ("yfinance_intraday", "ok")


def test_intraday_recovers_missing_batch_symbol_with_single_request(monkeypatch):
    frame = pd.DataFrame(
        {"Open": [100.0], "High": [103.0], "Low": [99.0], "Close": [102.0], "Volume": [1000.0]},
        index=[pd.Timestamp("2027-01-04", tz="UTC")],
    )
    calls = []
    monkeypatch.setattr(
        equity,
        "_download_yfinance_batch",
        lambda symbols: {s: frame for s in symbols if s != "AAPL"},
    )
    monkeypatch.setattr(
        equity,
        "_download_yfinance",
        lambda symbol, period="5y": frame if (symbol, period) == ("AAPL", "5d") else pd.DataFrame(),
    )
    monkeypatch.setattr(equity, "_download_stooq", lambda _symbol: pd.DataFrame())
    monkeypatch.setattr(equity, "upsert_asset", lambda *_args, **_kwargs: 7)
    monkeypatch.setattr(equity, "_store_bars", lambda *_args: 1)
    monkeypatch.setattr(equity, "record_source_health", lambda *args, **kwargs: calls.append((args, kwargs)))

    stats = equity.collect_intraday()

    assert stats["succeeded"] == 9
    assert stats["failed"] == 0
    assert stats["single_recovered"] == 1
    assert stats["fallback"] == 0
    assert calls[0][0][:2] == ("yfinance_intraday", "degraded")
    assert calls[0][1]["api_usage"]["single_requests"] == 1
    assert calls[0][1]["coverage"]["failed_symbols"] == []


def test_intraday_uses_only_recent_stooq_rows_as_last_resort(monkeypatch):
    index = pd.date_range("2026-12-24", periods=8, tz="UTC")
    fallback = pd.DataFrame(
        {"Open": 100.0, "High": 103.0, "Low": 99.0, "Close": 102.0, "Volume": 1000.0},
        index=index,
    )
    stored = []
    calls = []
    monkeypatch.setattr(equity, "_download_yfinance_batch", lambda _symbols: {})
    monkeypatch.setattr(equity, "_download_yfinance", lambda *_args, **_kwargs: pd.DataFrame())
    monkeypatch.setattr(
        equity,
        "_download_stooq",
        lambda symbol: fallback if symbol == "AAPL" else pd.DataFrame(),
    )
    monkeypatch.setattr(equity, "upsert_asset", lambda *_args, **_kwargs: 7)
    monkeypatch.setattr(
        equity,
        "_store_bars",
        lambda _asset_id, frame, source: stored.append((frame, source)) or len(frame),
    )
    monkeypatch.setattr(equity, "record_source_health", lambda *args, **kwargs: calls.append((args, kwargs)))

    stats = equity.collect_intraday()

    assert stats["succeeded"] == 1
    assert stats["failed"] == 8
    assert stats["fallback"] == 1
    assert len(stored) == 1
    assert stored[0][1] == "stooq"
    pd.testing.assert_frame_equal(stored[0][0], fallback.tail(5))
    assert calls[0][1]["coverage"]["failed_symbols"] == [
        "SOXL", "INTC", "ASML", "TSLA", "SNDK", "SPCX", "NVDA", "SPY"
    ]


def test_store_bars_upserts_ohlcv_for_intraday_refresh(monkeypatch):
    class Session:
        def __init__(self):
            self.statements = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, statement):
            self.statements.append(statement)

        def commit(self):
            return None

    session = Session()
    monkeypatch.setattr(equity, "SessionLocal", lambda: session)
    frame = pd.DataFrame(
        {"Open": [100.0], "High": [103.0], "Low": [99.0], "Close": [102.0], "Volume": [1000.0]},
        index=[pd.Timestamp("2027-01-04", tz="UTC")],
    )

    assert equity._store_bars(7, frame, "yfinance") == 1
    compiled = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT" in compiled
    assert "DO UPDATE" in compiled


def test_intraday_and_frequent_publish_are_registered():
    class Scheduler:
        def __init__(self):
            self.registered = {}

        def add_job(self, fn, trigger, id, replace_existing):
            self.registered[id] = (fn, str(trigger), replace_existing)

    scheduler = Scheduler()
    jobs.register(scheduler)

    assert scheduler.registered["job.equity_intraday"][0] is jobs.run_equity_intraday
    assert "equity_intraday" in ALLOWED_JOBS
    assert "0:15:00" in scheduler.registered["job.publish"][1]
