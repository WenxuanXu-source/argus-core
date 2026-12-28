"""加密市场采集：Binance 公开接口（K线/资金费率/持仓量）+ CoinGecko 全局指标。"""

import logging
from datetime import date, datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import CollectError, record_source_health, upsert_asset, utcnow
from argus.db.models import CryptoDerivative, MacroObservation, MacroSeries, MarketBar
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.crypto")

BINANCE = "https://api.binance.com"
COINGECKO = "https://api.coingecko.com/api/v3"
SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
GLOBAL_SERIES = {"CRYPTO_TOTAL_MCAP": "总市值", "BTC_DOMINANCE": "BTC 市占率"}


def _get_json(url: str, params: dict | None = None, timeout: int = 30) -> dict | list:
    try:
        r = httpx.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as exc:
        raise CollectError(f"request failed {url}: {exc}") from exc


def collect_klines() -> dict:
    stats = {"bars": 0, "errors": 0}
    for sym in SYMBOLS:
        asset_id = upsert_asset(sym, "crypto", sym, exchange="binance")
        try:
            data = _get_json(f"{BINANCE}/api/v3/klines", {"symbol": sym, "interval": "1d", "limit": 1000})
            rows = []
            for k in data:
                ts = datetime.fromtimestamp(k[0] / 1000, tz=timezone.utc)
                rows.append(
                    {
                        "asset_id": asset_id,
                        "ts": ts,
                        "open": float(k[1]),
                        "high": float(k[2]),
                        "low": float(k[3]),
                        "close": float(k[4]),
                        "volume": float(k[5]),
                        "source": "binance",
                    }
                )
            with SessionLocal() as s:
                s.execute(pg_insert(MarketBar).values(rows).on_conflict_do_nothing())
                s.commit()
            stats["bars"] += len(rows)
        except CollectError:
            stats["errors"] += 1
            log.exception("binance klines failed for %s", sym)
    record_source_health(
        "binance",
        "ok" if stats["errors"] == 0 else "degraded",
        last_update=utcnow(),
        missing=stats["errors"],
        coverage={"symbols": SYMBOLS},
    )
    return stats


OKX = "https://www.okx.com"
OKX_INST = {s: f"{s[:3]}-{s[3:]}-SWAP" for s in SYMBOLS}


def collect_derivatives() -> dict:
    """资金费率/持仓量：Binance fapi 优先，OKX 兜底。"""
    stats = {"funding": 0, "oi": 0, "errors": 0}
    now = datetime.now(timezone.utc)
    for sym in SYMBOLS:
        asset_id = upsert_asset(sym, "crypto", sym, exchange="binance")
        funding_rate, open_interest, source = None, None, "binance"
        try:
            funding = _get_json(f"{BINANCE}/fapi/v1/fundingRate", {"symbol": sym, "limit": 1})
            oi = _get_json(f"{BINANCE}/fapi/v1/openInterest", {"symbol": sym})
            funding_rate = float(funding[0]["fundingRate"]) if funding else None
            open_interest = float(oi.get("openInterest", 0)) if isinstance(oi, dict) else None
        except CollectError:
            try:
                inst = OKX_INST[sym]
                funding = _get_json(f"{OKX}/api/v5/public/funding-rate", {"instId": inst})
                oi = _get_json(f"{OKX}/api/v5/public/open-interest", {"instType": "SWAP", "instId": inst})
                fr_data = funding.get("data") if isinstance(funding, dict) else None
                oi_data = oi.get("data") if isinstance(oi, dict) else None
                funding_rate = float(fr_data[0]["fundingRate"]) if fr_data else None
                open_interest = float(oi_data[0]["oi"]) if oi_data else None
                source = "okx"
            except (CollectError, KeyError, IndexError, ValueError):
                stats["errors"] += 1
                log.exception("derivatives failed for %s on both sources", sym)
                continue
        with SessionLocal() as s:
            s.add(
                CryptoDerivative(
                    asset_id=asset_id,
                    ts=now,
                    funding_rate=funding_rate,
                    open_interest=open_interest,
                    source=source,
                )
            )
            s.commit()
        stats["funding"] += 1
        stats["oi"] += 1
    return stats


def collect_global() -> dict:
    """CoinGecko 全局指标 → macro_observations（source=coingecko）。"""
    try:
        data = _get_json(f"{COINGECKO}/global", timeout=20)
        mcap = data["data"]["total_market_cap"].get("usd")
        dom = data["data"]["market_cap_percentage"].get("btc")
        today = date.today()
        with SessionLocal() as s:
            for sid, name in GLOBAL_SERIES.items():
                stmt = (
                    pg_insert(MacroSeries)
                    .values(
                        series_id=sid,
                        title=name,
                        units="usd" if sid.endswith("MCAP") else "pct",
                        source="coingecko",
                    )
                    .on_conflict_do_nothing()
                )
                s.execute(stmt)
            s.commit()
        with SessionLocal() as s:
            if mcap:
                s.execute(
                    pg_insert(MacroObservation)
                    .values(series_id="CRYPTO_TOTAL_MCAP", obs_date=today, value=float(mcap), vintage_date=today)
                    .on_conflict_do_nothing()
                )
            if dom:
                s.execute(
                    pg_insert(MacroObservation)
                    .values(series_id="BTC_DOMINANCE", obs_date=today, value=float(dom), vintage_date=today)
                    .on_conflict_do_nothing()
                )
            s.commit()
        record_source_health("coingecko", "ok", last_update=utcnow())
        return {"mcap": mcap, "btc_dominance": dom}
    except (CollectError, KeyError) as exc:
        record_source_health("coingecko", "down", last_update=utcnow(), detail=str(exc))
        log.warning("coingecko global failed: %s", exc)
        return {"mcap": None, "btc_dominance": None}