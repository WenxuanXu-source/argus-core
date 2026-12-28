"""定时作业注册：采集 + 质量检查 + 存储状态。全部经幂等执行器。"""

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from argus.backup import engine as backup
from argus.collectors import crypto, equity, fred, metals, news, polymarket
from argus.processing import quality
from argus.publish import engine as publish
from argus.scheduler.executor import run_idempotent

log = logging.getLogger("argus.scheduler.jobs")


def _key(prefix: str, ts: datetime, fmt: str) -> str:
    return f"{prefix}_{ts.strftime(fmt)}"


def run_fred() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.fred", _key("fred", now, "%Y-%m-%d"), lambda: fred.collect())


def run_equity() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.equity", _key("equity", now, "%Y-%m-%d"), equity.collect)


def run_crypto_klines() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.crypto_klines", _key("klines", now, "%Y-%m-%dT%H"), crypto.collect_klines)


def run_crypto_derivatives() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent(
        "collect.crypto_derivatives", _key("deriv", now, "%Y-%m-%dT%H"), crypto.collect_derivatives
    )


def run_coingecko() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.coingecko", _key("cgg", now, "%Y-%m-%dT%H"), crypto.collect_global)


def run_polymarket() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.polymarket", _key("poly", now, "%Y-%m-%dT%H:%M"), polymarket.collect)


def run_news() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.news", _key("news", now, "%Y-%m-%dT%H:%M"), news.collect)


def run_metals() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.metals", _key("metals", now, "%Y-%m-%d"), metals.collect)


def run_publish() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.publish", _key("publish", now, "%Y-%m-%dT%H:%M"), publish.publish)


def run_backup() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.backup", _key("backup", now, "%Y-%m-%d"), backup.backup)


def run_quality() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.quality", _key("quality", now, "%Y-%m-%dT%H"), quality.check_all)


def run_storage_status() -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.storage", _key("storage", now, "%Y-%m-%dT%H"), quality.check_storage)


CATCHUP = [
    run_fred,
    run_equity,
    run_crypto_klines,
    run_crypto_derivatives,
    run_coingecko,
    run_polymarket,
    run_news,
    run_metals,
    run_publish,
    run_backup,
    run_quality,
    run_storage_status,
]


def catch_up_all() -> None:
    for fn in CATCHUP:
        try:
            fn()
        except Exception:
            log.exception("catch-up job %s failed", fn.__name__)


def register(sched: BackgroundScheduler) -> None:
    sched.add_job(run_fred, CronTrigger(hour=14, minute=0), id="job.fred", replace_existing=True)
    sched.add_job(run_equity, CronTrigger(hour=22, minute=30), id="job.equity", replace_existing=True)
    sched.add_job(
        run_crypto_klines, IntervalTrigger(hours=6), id="job.crypto_klines", replace_existing=True
    )
    sched.add_job(
        run_crypto_derivatives, IntervalTrigger(hours=1), id="job.crypto_derivatives", replace_existing=True
    )
    sched.add_job(run_coingecko, IntervalTrigger(hours=1), id="job.coingecko", replace_existing=True)
    sched.add_job(
        run_polymarket, IntervalTrigger(minutes=30), id="job.polymarket", replace_existing=True
    )
    sched.add_job(run_news, IntervalTrigger(minutes=30), id="job.news", replace_existing=True)
    sched.add_job(run_metals, IntervalTrigger(hours=12), id="job.metals", replace_existing=True)
    sched.add_job(run_publish, IntervalTrigger(minutes=30), id="job.publish", replace_existing=True)
    sched.add_job(
        run_backup, CronTrigger(hour=16, minute=0), id="job.backup", replace_existing=True
    )
    sched.add_job(run_quality, IntervalTrigger(hours=1), id="job.quality", replace_existing=True)
    sched.add_job(run_storage_status, IntervalTrigger(hours=1), id="job.storage", replace_existing=True)