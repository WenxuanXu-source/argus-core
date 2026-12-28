import time
from datetime import datetime, timezone

from fastapi import FastAPI
from sqlalchemy import text

from argus import __version__
from argus.config import settings
from argus.db.session import engine
from argus.storage import find_data_volume

STARTED_AT = time.time()

app = FastAPI(title="ARGUS Core API", version=__version__)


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
        "live_trading_enabled": settings.live_trading_enabled,
    }