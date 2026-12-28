"""FRED 宏观数据采集（含修订版本 vintage 追踪）。

历史预测只能使用 prediction_time 之前已发布的 vintage；
本采集器在数值发生修订时写入新 vintage_date 行，保留旧版本。
"""

import logging
from datetime import date, datetime, timezone

import httpx
from sqlalchemy import select

from argus.collectors.base import CollectError, record_source_health, utcnow
from argus.config import settings
from argus.db.models import MacroObservation, MacroSeries
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.fred")

BASE = "https://api.stlouisfed.org"
SOURCE_ID = "fred"

# 初始序列：利率/通胀/就业/GDP/联储/美元/黄金/原油/股指
SERIES = [
    "DFEDTARU", "WALCL",
    "DGS1MO", "DGS3MO", "DGS2", "DGS5", "DGS10", "DGS30", "T10YIE",
    "CPIAUCSL", "CPILFESL", "PCEPI", "PCEPILFE", "PPIACO",
    "UNRATE", "PAYEMS", "IC4WSA",
    "GDP", "GDPC1",
    "DTWEXBGS", "DCOILWTICO",
    "SP500", "NASDAQCOM", "DJIA", "VIXCLS",
]


def _get(path: str, params: dict) -> dict:
    params = {**params, "api_key": settings.fred_api_key, "file_type": "json"}
    try:
        r = httpx.get(f"{BASE}{path}", params=params, timeout=30)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as exc:
        # 错误信息不带 api_key
        safe = str(exc).replace(settings.fred_api_key, "***") if settings.fred_api_key else str(exc)
        raise CollectError(f"FRED request failed: {safe}") from exc


def fetch_series_meta(series_id: str) -> tuple[str, str]:
    data = _get("/fred/series", {"series_id": series_id})
    series = (data.get("seriess") or [{}])[0]
    return series.get("title", series_id), series.get("units", "")


def fetch_observations(series_id: str) -> list[dict]:
    data = _get(
        "/fred/series/observations",
        {"series_id": series_id, "observation_start": "1776-07-04"},
    )
    return data.get("observations") or []


def collect(series_ids: list[str] | None = None) -> dict:
    """全量采集（幂等任务调用）。返回统计。"""
    if not settings.fred_api_key:
        raise CollectError("FRED_API_KEY not configured")

    series_ids = series_ids or SERIES
    today = date.today()
    stats = {"series": len(series_ids), "inserted": 0, "updated": 0, "errors": 0}

    for sid in series_ids:
        try:
            title, units = fetch_series_meta(sid)
            with SessionLocal() as s:
                stmt = (
                    select(MacroSeries)
                    .where(MacroSeries.series_id == sid)
                )
                row = s.execute(stmt).scalar_one_or_none()
                if row is None:
                    s.add(MacroSeries(series_id=sid, title=title, units=units, source="FRED"))
                else:
                    row.title, row.units = title, units
                s.commit()

            obs = fetch_observations(sid)
            with SessionLocal() as s:
                latest = {}
                for od, val, vd in s.execute(
                    select(MacroObservation.obs_date, MacroObservation.value, MacroObservation.vintage_date)
                    .where(MacroObservation.series_id == sid)
                    .order_by(MacroObservation.vintage_date)
                ).all():
                    latest[od] = (val, vd)

                for o in obs:
                    raw = o.get("value", ".")
                    if raw == ".":
                        continue
                    try:
                        val = float(raw)
                    except ValueError:
                        continue
                    od = date.fromisoformat(o["date"])
                    rel = o.get("realtime_start")
                    prev = latest.get(od)
                    if prev is not None and prev[0] == val:
                        continue
                    s.add(
                        MacroObservation(
                            series_id=sid,
                            obs_date=od,
                            value=val,
                            release_date=date.fromisoformat(rel) if rel else None,
                            vintage_date=today,
                        )
                    )
                    latest[od] = (val, today)
                    stats["updated" if prev is not None else "inserted"] += 1
                s.commit()
        except CollectError:
            stats["errors"] += 1
            log.exception("FRED series %s failed", sid)

    record_source_health(
        SOURCE_ID,
        "ok" if stats["errors"] == 0 else "degraded",
        last_update=utcnow(),
        missing=stats["errors"],
        api_usage={"requests": 2 * len(series_ids)},
        coverage={"series": len(series_ids)},
    )
    return stats