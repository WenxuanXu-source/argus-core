"""幂等任务执行器：同一 idempotency_key 只执行一次，防止重复采集/重复交易。"""

import logging
import traceback
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select, update

from argus.db.models import SystemLog, Task
from argus.db.session import SessionLocal

log = logging.getLogger("argus.scheduler")


def reset_stale_running() -> int:
    """进程重启后清理僵尸 running 任务（上个实例被杀时遗留）。"""
    with SessionLocal() as s:
        result = s.execute(
            update(Task)
            .where(Task.status == "running")
            .values(status="error", finished_at=utcnow())
        )
        s.commit()
        return result.rowcount or 0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_idempotent(kind: str, key: str, fn: Callable[[], None]) -> str:
    """执行 fn 并写入 tasks 表。返回 'ok' | 'skipped' | 'error'。"""
    with SessionLocal() as s:
        task = s.execute(select(Task).where(Task.idempotency_key == key)).scalar_one_or_none()
        if task is not None and task.status in ("ok", "running"):
            return "skipped"
        if task is None:
            task = Task(kind=kind, idempotency_key=key)
            s.add(task)
        task.status = "running"
        task.started_at = utcnow()
        task.attempts = (task.attempts or 0) + 1
        s.commit()
        task_id = task.task_id

    try:
        fn()
    except Exception:
        detail = traceback.format_exc()[-4000:]
        with SessionLocal() as s:
            task = s.get(Task, task_id)
            task.status = "error"
            task.finished_at = utcnow()
            s.add(SystemLog(level="error", component=f"task.{kind}", message=f"{key} failed", detail={"trace": detail}))
            s.commit()
        log.error("task %s (%s) failed: %s", kind, key, detail[-500:])
        return "error"

    with SessionLocal() as s:
        task = s.get(Task, task_id)
        task.status = "ok"
        task.finished_at = utcnow()
        s.commit()
    return "ok"


def log_event(level: str, component: str, message: str, detail: dict | None = None) -> None:
    with SessionLocal() as s:
        s.add(SystemLog(level=level, component=component, message=message, detail=detail or {}))
        s.commit()