"""采集器基类：资产 upsert 与数据源健康记录。"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.db.models import Asset, DataSource, SourceHealth
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def upsert_asset(symbol: str, asset_class: str, name: str = "", exchange: str = "", meta: dict | None = None) -> int:
    """返回 asset_id。"""
    with SessionLocal() as s:
        stmt = (
            pg_insert(Asset)
            .values(symbol=symbol, asset_class=asset_class, name=name, exchange=exchange, meta=meta or {})
            .on_conflict_do_nothing(constraint="assets_symbol_asset_class_exchange_key")
        )
        s.execute(stmt)
        s.commit()
        return s.execute(
            select(Asset.asset_id).where(Asset.symbol == symbol, Asset.asset_class == asset_class)
        ).scalar_one()


def record_source_health(
    source_id: str,
    status: str,
    *,
    last_update: datetime | None = None,
    freshness_s: int | None = None,
    missing: int = 0,
    error_rate: float = 0.0,
    api_usage: dict | None = None,
    coverage: dict | None = None,
    detail: str | None = None,
) -> None:
    with SessionLocal() as s:
        s.add(
            SourceHealth(
                source_id=source_id,
                checked_at=utcnow(),
                status=status,
                last_update=last_update,
                freshness_s=freshness_s,
                missing=missing,
                error_rate=error_rate,
                api_usage=api_usage or {},
                coverage=coverage or {},
                detail=detail,
            )
        )
        s.commit()


def enabled_sources() -> list[str]:
    with SessionLocal() as s:
        return list(
            s.execute(select(DataSource.source_id).where(DataSource.enabled)).scalars()
        )


class CollectError(Exception):
    """采集失败（记录健康状态后抛出，由任务执行器记账）。"""