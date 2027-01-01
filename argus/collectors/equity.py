"""美股采集：指数 + 主要 ETF，yfinance 为主，Stooq 为兜底。"""

import logging
from datetime import timezone

import pandas as pd
import yfinance as yf
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import record_source_health, upsert_asset, utcnow
from argus.db.models import MarketBar
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.equity")

SOURCE_ID = "yfinance"
INTRADAY_HEALTH_SOURCE = "yfinance_intraday"
FALLBACK_SOURCE = "stooq"

SYMBOLS = {
    "^GSPC": ("S&P 500", "index"),
    "^IXIC": ("NASDAQ Composite", "index"),
    "^DJI": ("Dow Jones Industrial Average", "index"),
    "^RUT": ("Russell 2000", "index"),
    "^VIX": ("CBOE Volatility Index", "index"),
    "SPY": ("SPDR S&P 500 ETF", "equity"),
    "QQQ": ("Invesco QQQ Trust", "equity"),
    "IWM": ("iShares Russell 2000 ETF", "equity"),
    "SOXL": ("Direxion Daily Semiconductor Bull 3X Shares", "equity"),
    "INTC": ("Intel Corporation", "equity"),
    "ASML": ("ASML Holding NV", "equity"),
    "TSLA": ("Tesla, Inc.", "equity"),
    "AAPL": ("Apple Inc.", "equity"),
    "SNDK": ("Sandisk Corporation", "equity"),
    "SPCX": ("Space Exploration Technologies Corp.", "equity"),
    "NVDA": ("NVIDIA Corporation", "equity"),
}

FOCUS_SYMBOLS = ("SOXL", "INTC", "ASML", "TSLA", "AAPL", "SNDK", "SPCX", "NVDA")


def collect() -> dict:
    stats = {"symbols": len(SYMBOLS), "bars": 0, "fallback": 0}
    for symbol, (name, cls) in SYMBOLS.items():
        asset_id = upsert_asset(symbol, cls, name, exchange="US")
        df = _download_yfinance(symbol)
        source = SOURCE_ID
        if df is None or df.empty:
            df = _download_stooq(symbol)
            source = FALLBACK_SOURCE
            stats["fallback"] += 1
        if df is None or df.empty:
            log.warning("no data for %s from either source", symbol)
            continue
        stats["bars"] += _store_bars(asset_id, df, source)
    record_source_health(
        SOURCE_ID,
        "ok",
        last_update=utcnow(),
        api_usage={"symbols": len(SYMBOLS)},
        coverage={"symbols": sorted(SYMBOLS)},
    )
    return stats


def collect_intraday() -> dict:
    symbols = FOCUS_SYMBOLS + ("SPY",)
    frames = _download_yfinance_batch(symbols)
    stats = {
        "symbols": len(symbols),
        "succeeded": 0,
        "failed": 0,
        "bars": 0,
        "single_recovered": 0,
        "fallback": 0,
    }
    single_requests = 0
    failed_symbols = []
    for symbol in symbols:
        name, cls = SYMBOLS[symbol]
        frame = frames.get(symbol)
        source = SOURCE_ID
        if frame is None or frame.empty:
            single_requests += 1
            frame = _download_yfinance(symbol, period="5d")
            if not frame.empty:
                stats["single_recovered"] += 1
        if frame is None or frame.empty:
            frame = _download_stooq(symbol).tail(5)
            source = FALLBACK_SOURCE
            if not frame.empty:
                stats["fallback"] += 1
        if frame is None or frame.empty:
            stats["failed"] += 1
            failed_symbols.append(symbol)
            continue
        asset_id = upsert_asset(symbol, cls, name, exchange="US")
        stats["bars"] += _store_bars(asset_id, frame, source)
        stats["succeeded"] += 1
    status = (
        "ok"
        if stats["succeeded"] == len(symbols)
        and not stats["single_recovered"]
        and not stats["fallback"]
        else "degraded"
        if stats["succeeded"]
        else "down"
    )
    record_source_health(
        INTRADAY_HEALTH_SOURCE,
        status,
        last_update=utcnow() if stats["succeeded"] else None,
        api_usage={
            "symbols": len(symbols),
            "batch_requests": 1,
            "single_requests": single_requests,
        },
        coverage={
            "succeeded": stats["succeeded"],
            "failed": stats["failed"],
            "single_recovered": stats["single_recovered"],
            "fallback": stats["fallback"],
            "failed_symbols": failed_symbols,
        },
    )
    return stats


def _download_yfinance_batch(symbols: tuple[str, ...]) -> dict[str, pd.DataFrame]:
    try:
        downloaded = yf.download(
            list(symbols),
            period="5d",
            interval="1d",
            auto_adjust=True,
            group_by="ticker",
            progress=False,
            threads=True,
            timeout=20,
        )
    except Exception as exc:
        log.warning("intraday batch failed: %s", exc)
        return {}
    if downloaded.empty or not isinstance(downloaded.columns, pd.MultiIndex):
        return {}
    return {
        symbol: downloaded[symbol].dropna(how="all")
        for symbol in symbols
        if symbol in downloaded.columns.get_level_values(0)
    }


def _download_yfinance(symbol: str, period: str = "5y") -> pd.DataFrame:
    try:
        df = yf.download(
            symbol,
            period=period,
            interval="1d",
            auto_adjust=True,
            progress=False,
            threads=False,
            timeout=20,
        )
    except Exception as exc:  # yfinance 抛错类型繁杂，统一兜底
        log.warning("yfinance failed for %s: %s", symbol, exc)
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def _download_stooq(symbol: str) -> pd.DataFrame:
    import io

    import httpx

    stooq_sym = symbol.lower()
    index_map = {"^gspc": "^spx", "^ixic": "^ndq", "^dji": "^dji", "^rut": "^rut", "^vix": "^vix"}
    stooq_sym = index_map.get(stooq_sym, f"{stooq_sym}.us")
    url = f"https://stooq.com/q/d/l/?s={stooq_sym}&i=d"
    try:
        r = httpx.get(url, timeout=30)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text))
        if "Close" not in df.columns:
            return pd.DataFrame()
        df["Datetime"] = pd.to_datetime(df["Date"]).dt.tz_localize("UTC")
        df = df.set_index("Datetime")
        df = df.rename(columns={"Open": "Open", "High": "High", "Low": "Low", "Close": "Close", "Volume": "Volume"})
        return df[["Open", "High", "Low", "Close", "Volume"]]
    except Exception as exc:
        log.warning("stooq failed for %s: %s", symbol, exc)
        return pd.DataFrame()


def _store_bars(asset_id: int, df: pd.DataFrame, source: str) -> int:
    rows = []
    for ts, row in df.iterrows():
        if pd.isna(row.get("Close")):
            continue
        ts_dt = ts.to_pydatetime()
        if ts_dt.tzinfo is None:
            ts_dt = ts_dt.replace(tzinfo=timezone.utc)
        rows.append(
            {
                "asset_id": asset_id,
                "ts": ts_dt,
                "open": _num(row.get("Open")),
                "high": _num(row.get("High")),
                "low": _num(row.get("Low")),
                "close": _num(row["Close"]),
                "volume": _num(row.get("Volume")),
                "source": source,
            }
        )
    if not rows:
        return 0
    statement = pg_insert(MarketBar).values(rows)
    statement = statement.on_conflict_do_update(
        index_elements=["asset_id", "ts", "source"],
        set_={
            "open": statement.excluded.open,
            "high": statement.excluded.high,
            "low": statement.excluded.low,
            "close": statement.excluded.close,
            "volume": statement.excluded.volume,
            "collected_at": utcnow(),
        },
    )
    with SessionLocal() as s:
        s.execute(statement)
        s.commit()
    return len(rows)


def _num(v) -> float | None:
    if v is None or pd.isna(v):
        return None
    return float(v)