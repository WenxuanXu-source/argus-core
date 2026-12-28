"""贵金属现货采集：Yahoo GC=F（COMEX 黄金期货）日线 → macro_observations。

FRED 已于 2022 年下架 LBMA 金价序列，Stooq 亦无金价 CSV，改用 yfinance。
"""

import logging
from datetime import date

import pandas as pd
import yfinance as yf
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import CollectError, record_source_health, utcnow
from argus.db.models import MacroObservation, MacroSeries
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.metals")

SOURCE_ID = "yfinance"
SERIES_ID = "GOLD_PRICE_USD"
TITLE = "Gold Futures Price (COMEX GC=F)"
UNITS = "USD per troy ounce"
SYMBOL = "GC=F"


def collect() -> dict:
    try:
        df = yf.download(SYMBOL, period="5y", interval="1d", auto_adjust=True, progress=False, threads=False)
    except Exception as exc:
        raise CollectError(f"yfinance gold request failed: {exc}") from exc

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if df.empty or "Close" not in df.columns:
        raise CollectError("yfinance gold returned no rows")

    today = date.today()
    with SessionLocal() as s:
        row = s.execute(select(MacroSeries).where(MacroSeries.series_id == SERIES_ID)).scalar_one_or_none()
        if row is None:
            s.add(MacroSeries(series_id=SERIES_ID, title=TITLE, units=UNITS, source="Yahoo Finance"))
        else:
            row.title, row.units, row.source = TITLE, UNITS, "Yahoo Finance"
        s.commit()

    inserted = 0
    with SessionLocal() as s:
        latest = {}
        for od, val in s.execute(
            select(MacroObservation.obs_date, MacroObservation.value)
            .where(MacroObservation.series_id == SERIES_ID)
        ).all():
            latest[od] = val

        for ts, r in df.iterrows():
            close = r.get("Close")
            if close is None or pd.isna(close):
                continue
            od = ts.to_pydatetime().date()
            val = float(close)
            if latest.get(od) == val:
                continue
            # 金价为实时行情而非修订序列：同日重采时覆盖最新 vintage 行
            s.execute(
                pg_insert(MacroObservation)
                .values(series_id=SERIES_ID, obs_date=od, value=val, release_date=od, vintage_date=today)
                .on_conflict_do_update(
                    constraint="macro_observations_pkey",
                    set_={"value": val, "release_date": od},
                )
            )
            latest[od] = val
            inserted += 1
        s.commit()

    record_source_health(
        SOURCE_ID,
        "ok",
        last_update=utcnow(),
        api_usage={"requests": 1},
        coverage={"gold": SERIES_ID},
    )
    return {"series": 1, "inserted": inserted}
