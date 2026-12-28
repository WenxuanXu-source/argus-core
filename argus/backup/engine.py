"""数据库备份引擎：pg_dump 到数据卷 H:\\ARGUS\\backup，保留最近 14 份。

数据卷断开时降级跳过，不崩溃。
"""

import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from argus.config import settings
from argus.storage import find_data_volume

log = logging.getLogger("argus.backup")

KEEP = 14


def backup() -> dict:
    vol = find_data_volume()
    if not vol.connected or not vol.root:
        return {"backed_up": False, "reason": "data volume unavailable", "file": None}

    backup_dir = Path(vol.root) / "DATABASE" / "BACKUPS"
    backup_dir.mkdir(parents=True, exist_ok=True)

    url = make_url(settings.argus_db_url)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"argus_{stamp}.dump"

    env = {**os.environ, "PGPASSWORD": url.password or ""}
    cmd = [
        "E:\\Postgre SQL\\bin\\pg_dump.exe",
        "-Fc",
        "--no-owner",
        "-h", url.host or "127.0.0.1",
        "-p", str(url.port or 5432),
        "-U", url.username or "argus",
        "-d", url.database or "argus",
        "-f", str(dest),
    ]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=1800)
    except (subprocess.TimeoutExpired, OSError) as exc:
        log.error("pg_dump failed: %s", exc)
        return {"backed_up": False, "reason": str(exc), "file": None}

    if proc.returncode != 0:
        log.error("pg_dump stderr: %s", proc.stderr[-500:])
        return {"backed_up": False, "reason": proc.stderr[-200:], "file": None}

    kept = _prune(backup_dir)
    size = dest.stat().st_size
    return {"backed_up": True, "file": str(dest), "size_bytes": size, "kept": kept}


def _prune(backup_dir: Path) -> int:
    files = sorted(backup_dir.glob("argus_*.dump"), reverse=True)
    for old in files[KEEP:]:
        old.unlink(missing_ok=True)
    return min(len(files), KEEP)
