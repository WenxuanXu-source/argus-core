"""APScheduler 引擎 + 作业注册（PG 持久化，重启不丢任务）。"""

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from argus.config import settings

log = logging.getLogger("argus.scheduler")

scheduler: BackgroundScheduler | None = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def build_scheduler() -> BackgroundScheduler:
    global scheduler
    scheduler = BackgroundScheduler(
        jobstores={"default": SQLAlchemyJobStore(url=settings.argus_db_url)},
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600},
    )
    return scheduler


def register_jobs() -> None:
    from argus.scheduler import jobs

    assert scheduler is not None
    jobs.register(scheduler)


def start() -> BackgroundScheduler:
    sched = build_scheduler()
    register_jobs()
    sched.start()
    return sched


def shutdown() -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)