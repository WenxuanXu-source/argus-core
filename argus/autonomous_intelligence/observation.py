"""OBSERVE 阶段：系统自观察快照。

采集各数据表的新鲜度（age of latest row）、行数、来源健康、任务队列状态，
写入 aie_observations。全部为真实 SQL 聚合，不做任何虚构。
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.observation")

# 表 → 时间列（用于新鲜度检查）
FRESHNESS_TABLES = {
    "market_bars": "collected_at",
    "crypto_derivatives": "collected_at",
    "polymarket_prices": "collected_at",
    "macro_observations": "collected_at",
    "news_items": "collected_at",
}

COUNT_TABLES = (
    "assets", "market_bars", "crypto_derivatives", "polymarket_markets",
    "polymarket_prices", "macro_observations", "news_items", "predictions",
    "prediction_evaluations", "agent_runs", "detected_events", "trades",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def observe() -> dict:
    """执行一次系统自观察，返回真实计数摘要。"""
    freshness: dict = {}
    counts: dict = {}
    anomalies: list = []
    with SessionLocal() as s:
        for table, col in FRESHNESS_TABLES.items():
            row = s.execute(text(f"select max({col}) from {table}")).one_or_none()
            latest = row[0] if row else None
            if latest is None:
                freshness[table] = None
                anomalies.append({"kind": "no_data", "table": table})
                continue
            age_h = round((utcnow() - latest).total_seconds() / 3600, 2)
            freshness[table] = {"latest": latest.isoformat(), "age_hours": age_h}
            # 新闻 6h、行情 12h 未更新视为陈旧（采集频率不同，阈值宽松、如实标注）
            limit_h = 6 if table == "news_items" else 12
            if age_h > limit_h:
                anomalies.append({"kind": "stale_data", "table": table, "age_hours": age_h})

        for table in COUNT_TABLES:
            try:
                counts[table] = s.execute(text(f"select count(*) from {table}")).scalar_one()
            except Exception:
                s.rollback()
                counts[table] = None

        source_health = {}
        for r in s.execute(
            text(
                "select distinct on (source_id) source_id, status, checked_at "
                "from source_health order by source_id, checked_at desc"
            )
        ):
            source_health[r.source_id] = r.status
            if r.status != "ok":
                anomalies.append({"kind": "source_unhealthy", "source": r.source_id, "status": r.status})

        tasks_24h = s.execute(
            text(
                "select status, count(*) from tasks "
                "where scheduled_at > now() - interval '24 hours' group by status"
            )
        ).all()
        task_stats = {st: n for st, n in tasks_24h}
        if task_stats.get("error", 0) > 0:
            anomalies.append({"kind": "task_errors_24h", "count": task_stats["error"]})

        s.execute(
            text(
                "insert into aie_observations (kind, data_freshness, counts, anomalies, payload) "
                "values ('system_snapshot', cast(:f as jsonb), cast(:c as jsonb), cast(:a as jsonb), cast(:p as jsonb))"
            ),
            {
                "f": _dumps(freshness), "c": _dumps(counts), "a": _dumps(anomalies),
                "p": _dumps({"source_health": source_health, "tasks_24h": task_stats}),
            },
        )
        s.commit()

    log.info("observation: %s anomalies=%d", counts, len(anomalies))
    return {"anomalies": len(anomalies), "stale_tables": [a["table"] for a in anomalies if a["kind"] == "stale_data"]}


def _dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, default=str)
