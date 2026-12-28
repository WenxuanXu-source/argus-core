import time
from datetime import datetime, timezone

from fastapi import FastAPI
from sqlalchemy import select, text

from argus import __version__
from argus.config import settings
from argus.db.models import SourceHealth, Task
from argus.db.session import engine, SessionLocal
from argus.scheduler.engine import scheduler
from argus.storage import find_data_volume

STARTED_AT = time.time()

app = FastAPI(title="ARGUS Core API", version=__version__)

from argus.api.admin import router as admin_router  # noqa: E402

app.include_router(admin_router)


@app.get("/api/v1/health")
def health() -> dict:
    db_ok = False
    db_error = None
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    storage = find_data_volume()

    recent_tasks, recent_errors = [], []
    sources = []
    try:
        with SessionLocal() as s:
            rows = s.execute(select(Task).order_by(Task.task_id.desc()).limit(10)).scalars()
            recent_tasks = [
                {"kind": t.kind, "status": t.status, "key": t.idempotency_key}
                for t in rows
            ]
            err_rows = s.execute(select(Task).where(Task.status == "error").order_by(Task.task_id.desc()).limit(5)).scalars()
            recent_errors = [{"kind": t.kind, "key": t.idempotency_key} for t in err_rows]
            latest = {}
            for h in s.execute(select(SourceHealth).order_by(SourceHealth.checked_at)).scalars():
                latest[h.source_id] = h
            sources = [
                {"source": sid, "status": h.status, "last_update": (h.last_update or h.checked_at).isoformat()}
                for sid, h in latest.items()
            ]
    except Exception:
        pass

    return {
        "system": "ARGUS Core",
        "version": __version__,
        "time": datetime.now(timezone.utc).isoformat(),
        "uptime_s": round(time.time() - STARTED_AT),
        "database": {"connected": db_ok, "error": db_error},
        "data_volume": {
            "connected": storage.connected,
            "root": str(storage.root) if storage.root else None,
            "degraded_reason": storage.degraded_reason,
        },
        "scheduler": {"running": scheduler is not None and scheduler.running},
        "live_trading_enabled": settings.live_trading_enabled,
        "recent_tasks": recent_tasks,
        "recent_task_errors": recent_errors,
        "data_sources": sources,
    }