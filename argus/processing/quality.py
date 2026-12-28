"""数据质量检查 + 存储状态监控。"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select

from argus.collectors.base import record_source_health
from argus.db.models import SourceHealth, StorageStatusRow
from argus.db.session import SessionLocal
from argus.storage import find_data_volume

log = logging.getLogger("argus.processing")

# 各源允许的最大静默时长（秒），超时判 down
EXPECTED_INTERVAL_S = {
    "fred": 26 * 3600,
    "yfinance": 26 * 3600,
    "binance": 8 * 3600,
    "coingecko": 3 * 3600,
    "polymarket_gamma": 2 * 3600,
    "rss": 2 * 3600,
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def check_all() -> dict:
    now = utcnow()
    report = {}
    with SessionLocal() as s:
        for source_id, max_silence in EXPECTED_INTERVAL_S.items():
            last = s.execute(
                select(SourceHealth).where(SourceHealth.source_id == source_id).order_by(SourceHealth.checked_at.desc()).limit(1)
            ).scalar_one_or_none()
            if last is None:
                status, freshness, detail = "down", None, "no data collected yet"
            else:
                last_update = last.last_update or last.checked_at
                freshness = int((now - last_update).total_seconds())
                status = "ok" if freshness <= max_silence else "down"
                detail = None if status == "ok" else f"stale {freshness}s > {max_silence}s"
            report[source_id] = {"status": status, "freshness_s": freshness}
            record_source_health(source_id, status, last_update=last.last_update if last else None,
                                 freshness_s=freshness, detail=detail)
    return report


def check_storage() -> dict:
    status = find_data_volume()
    now = utcnow()
    volume = str(status.root) if status.root else "unknown"
    with SessionLocal() as s:
        row = s.get(StorageStatusRow, volume)
        if row is None:
            row = StorageStatusRow(volume=volume, connected=status.connected)
            s.add(row)
        row.connected = status.connected
        row.last_seen = now if status.connected else row.last_seen
        if status.connected:
            row.degraded_since = None
        elif row.degraded_since is None:
            row.degraded_since = now
        s.commit()
    return {"volume": volume, "connected": status.connected}