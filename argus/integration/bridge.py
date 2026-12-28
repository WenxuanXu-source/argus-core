"""ARGUS × PANOPTES 整合橋（PANOPTES 規格 Phase VI）。

獨立服務進程（uvicorn @ 127.0.0.1:8702），新增本套件表格，不改動 ARGUS 現有檔案或表：
- 每 5 分鐘：拉取 PANOPTES 事件卷宗（X-API-Key）→ 入庫 panoptes_dossiers → 金融關聯分析
  （讀 ARGUS 宏觀/市場資料）→ 回傳 argus_response → PANOPTES 合成聯合報告。
- 每小時：向 PANOPTES 推送市場信號（market_signal）。
- 全部交換落 integration_audit（append-only 語義：僅 INSERT）。
"""

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import dotenv_values
from sqlalchemy import MetaData, Table, Column, BigInteger, Text, Boolean, TIMESTAMP, JSON, create_engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.config import settings as argus_settings
from argus.db.session import engine as argus_engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("argus.integration")

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 8702

_env = dotenv_values(Path(__file__).resolve().parent.parent.parent / ".env")
PANOPTES_API = _env.get("PANOPTES_API_URL", "http://127.0.0.1:8701")
PANOPTES_KEY = _env.get("PANOPTES_INTEGRATION_KEY", "")

metadata = MetaData()

panoptes_dossiers = Table(
    "panoptes_dossiers", metadata,
    Column("dossier_id", Text, primary_key=True),
    Column("event_id", BigInteger),
    Column("title", Text),
    Column("summary", Text),
    Column("financial_relevance", Boolean, default=False),
    Column("financial_angles", JSON, default=list),
    Column("received_at", TIMESTAMP(timezone=True)),
    Column("analyzed_at", TIMESTAMP(timezone=True)),
    Column("argus_response", JSON),
)

integration_audit = Table(
    "integration_audit", metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("direction", Text),
    Column("kind", Text),
    Column("counterparty", Text),
    Column("payload", JSON),
    Column("status", Text),
    Column("error", Text),
    Column("created_at", TIMESTAMP(timezone=True)),
)

MARKET_SERIES = ["SP500", "VIXCLS", "GOLD_PRICE_USD", "DCOILWTICO", "DTWEXBGS", "CRYPTO_TOTAL_MCAP"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_tables() -> None:
    metadata.create_all(argus_engine, checkfirst=True)


def _audit(direction: str, kind: str, payload: dict, status: str = "ok", error: str | None = None) -> None:
    with argus_engine.begin() as conn:
        conn.execute(
            integration_audit.insert().values(
                direction=direction, kind=kind, counterparty="PANOPTES",
                payload=payload, status=status, error=error, created_at=utcnow(),
            )
        )


def _panoptes(method: str, path: str, body: dict | None = None) -> dict:
    headers = {"X-API-Key": PANOPTES_KEY}
    r = httpx.request(method, f"{PANOPTES_API}{path}", json=body, headers=headers, timeout=30)
    r.raise_for_status()
    return r.json()


def _market_context() -> dict:
    """從 ARGUS 資料庫讀取最新宏觀值（真實採集數據）。"""
    out = {}
    with argus_engine.connect() as conn:
        for sid in MARKET_SERIES:
            row = conn.execute(
                text(
                    """
                    select o.value, o.obs_date, m.title
                    from macro_observations o join macro_series m on m.series_id = o.series_id
                    where o.series_id = :sid
                      and o.obs_date = (select max(obs_date) from macro_observations where series_id = :sid)
                      and o.vintage_date = (
                          select max(vintage_date) from macro_observations
                          where series_id = :sid and obs_date = o.obs_date
                      )
                    """
                ),
                {"sid": sid},
            ).one_or_none()
            if row:
                out[sid] = {"value": row.value, "as_of": row.obs_date.isoformat(), "title": row.title}
    return out


def _affected_sectors(dossier: dict) -> list[str]:
    angles = dossier.get("financial_angles") or []
    title = (dossier.get("title") or "").lower()
    summary = (dossier.get("summary") or "").lower()
    text_all = f"{title} {summary}"
    sectors = []
    mapping = {
        "energy": ["energy", "oil", "gas", "pipeline", "opec", "crude", "lng"],
        "defense": ["military", "war", "missile", "defense", "conflict"],
        "technology": ["technology", "chip", "semiconductor", "ai"],
        "financials": ["bank", "central bank", "interest rate", "bond", "currency"],
        "materials": ["metal", "mining", "commodity", "steel"],
        "transport": ["shipping", "supply chain", "port", "logistics"],
    }
    for sector, keys in mapping.items():
        if sector in angles or any(k in text_all for k in keys):
            sectors.append(sector)
    return sectors or ["general_markets"]


def poll_outbox() -> dict:
    if not PANOPTES_KEY:
        return {"status": "no_key"}
    try:
        resp = _panoptes("GET", "/api/v1/integration/outbox")
        dossiers = resp.get("dossiers") or []
        processed = 0
        for d in dossiers:
            dossier_id = d.get("dossier_id")
            if not dossier_id:
                continue
            with argus_engine.begin() as conn:
                conn.execute(
                    pg_insert(panoptes_dossiers)
                    .values(
                        dossier_id=dossier_id, event_id=d.get("event_id"), title=d.get("title"),
                        summary=d.get("summary"),
                        financial_relevance=d.get("financial_relevance", False),
                        financial_angles=d.get("financial_angles") or [],
                        received_at=utcnow(),
                    )
                    .on_conflict_do_nothing()
                )
            _panoptes("POST", "/api/v1/integration/ack", {"dossier_id": dossier_id})
            _audit("in", "dossier", d)
            # 金融關聯分析（ARGUS 獨立分析，不採用 PANOPTES 結論）
            response = {
                "schema": "argus.response.v1",
                "dossier_id": dossier_id,
                "market_context": _market_context(),
                "affected_sectors": _affected_sectors(d),
                "risk_assessment": (
                    "基於 ARGUS 最新宏觀快照的市場語境（獨立於 PANOPTES 結論）；"
                    "具體標的級風險評估需結合 ARGUS 組合與預測模組，此處僅提供宏觀語境。"
                ),
                "provenance": {"system": "ARGUS", "generated_at": utcnow().isoformat()},
            }
            _panoptes("POST", "/api/v1/integration/receive", response)
            with argus_engine.begin() as conn:
                conn.execute(
                    panoptes_dossiers.update()
                    .where(panoptes_dossiers.c.dossier_id == dossier_id)
                    .values(argus_response=response, analyzed_at=utcnow())
                )
            _audit("out", "argus_response", response)
            processed += 1
        return {"status": "ok", "dossiers": processed}
    except Exception as exc:
        _audit("out", "poll_error", {}, status="error", error=str(exc)[:500])
        log.warning("poll_outbox failed: %s", exc)
        return {"status": "error", "error": str(exc)[:300]}


def push_market_signal() -> dict:
    if not PANOPTES_KEY:
        return {"status": "no_key"}
    signal = {
        "schema": "argus.market_signal.v1",
        "ts": utcnow().isoformat(),
        "payload": _market_context(),
        "provenance": {"system": "ARGUS"},
    }
    try:
        _panoptes("POST", "/api/v1/integration/receive", signal)
        _audit("out", "market_signal", signal)
        return {"status": "ok"}
    except Exception as exc:
        _audit("out", "market_signal", signal, status="error", error=str(exc)[:500])
        log.warning("push_market_signal failed: %s", exc)
        return {"status": "error", "error": str(exc)[:300]}


def main() -> None:
    _ensure_tables()
    sched = BackgroundScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1})
    sched.add_job(poll_outbox, IntervalTrigger(minutes=5), id="bridge.poll_outbox")
    sched.add_job(push_market_signal, IntervalTrigger(hours=1), id="bridge.push_signal")
    sched.start()
    log.info("ARGUS×PANOPTES bridge started on %s:%s", BRIDGE_HOST, BRIDGE_PORT)

    import uvicorn

    from fastapi import FastAPI

    app = FastAPI(title="ARGUS×PANOPTES Integration Bridge")
    started_at = time.time()

    @app.get("/api/v1/health")
    def health():
        return {"system": "ARGUS Integration Bridge", "panoptes_api": PANOPTES_API,
                "key_configured": bool(PANOPTES_KEY), "uptime": int(time.time() - started_at)}

    @app.get("/api/v1/status")
    def status():
        with argus_engine.connect() as conn:
            dossiers = conn.execute(text("select count(*) from panoptes_dossiers")).scalar_one()
            audits = conn.execute(text("select count(*) from integration_audit")).scalar_one()
        return {"dossiers_received": dossiers, "audit_events": audits}

    try:
        uvicorn.run(app, host=BRIDGE_HOST, port=BRIDGE_PORT, log_level="warning")
    finally:
        sched.shutdown(wait=False)


if __name__ == "__main__":
    main()
