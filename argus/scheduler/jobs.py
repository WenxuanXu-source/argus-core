"""定时作业注册：采集 + 质量检查 + 存储状态 + 智能管道（预测/评估/组合/风控/Agent/研发）。

全部经幂等执行器；force=True（管理端手动触发）时 key 附加 manual 时间戳，视为新任务。
"""

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from argus.backup import engine as backup
from argus.collectors import crypto, equity, fred, metals, news, polymarket, us_equity
from argus.processing import quality
from argus.publish import engine as publish
from argus.scheduler.executor import run_idempotent
from argus.stock import outlook as stock_outlook

log = logging.getLogger("argus.scheduler.jobs")


def _key(prefix: str, ts: datetime, fmt: str, force: bool = False) -> str:
    base = f"{prefix}_{ts.strftime(fmt)}"
    if force:
        base += f"_manual_{ts.strftime('%H%M%S')}"
    return base


def run_fred(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.fred", _key("fred", now, "%Y-%m-%d", force), lambda: fred.collect())


def run_equity(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.equity", _key("equity", now, "%Y-%m-%d", force), equity.collect)


def run_equity_intraday(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent(
        "collect.equity_intraday",
        _key("equity_intraday", now, "%Y-%m-%dT%H:%M", force),
        equity.collect_intraday,
    )


def run_stock_outlook(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent(
        "stock.outlook", _key("stock_outlook", now, "%Y-%m-%d", force), stock_outlook.generate
    )


def run_us_equity(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent(
        "collect.us_equity", _key("us_equity", now, "%Y-%m-%d", force), us_equity.collect
    )


def run_crypto_klines(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.crypto_klines", _key("klines", now, "%Y-%m-%dT%H", force), crypto.collect_klines)


def run_crypto_derivatives(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent(
        "collect.crypto_derivatives", _key("deriv", now, "%Y-%m-%dT%H", force), crypto.collect_derivatives
    )


def run_coingecko(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.coingecko", _key("cgg", now, "%Y-%m-%dT%H", force), crypto.collect_global)


def run_polymarket(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.polymarket", _key("poly", now, "%Y-%m-%dT%H:%M", force), polymarket.collect)


def run_news(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.news", _key("news", now, "%Y-%m-%dT%H:%M", force), news.collect)


def run_metals(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("collect.metals", _key("metals", now, "%Y-%m-%d", force), metals.collect)


def run_publish(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.publish", _key("publish", now, "%Y-%m-%dT%H:%M", force), publish.publish)


def run_backup(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.backup", _key("backup", now, "%Y-%m-%d", force), backup.backup)


def run_quality(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.quality", _key("quality", now, "%Y-%m-%dT%H", force), quality.check_all)


def run_storage_status(force: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return run_idempotent("system.storage", _key("storage", now, "%Y-%m-%dT%H", force), quality.check_storage)


def run_predictions(force: bool = False) -> str:
    from argus.prediction import lab

    now = datetime.now(timezone.utc)
    return run_idempotent("intel.predictions", _key("pred", now, "%Y-%m-%d", force), lab.generate)


def run_evaluate(force: bool = False) -> str:
    from argus.prediction import evaluate

    now = datetime.now(timezone.utc)

    def fn():
        evaluate.evaluate_expired()
        evaluate.compute_calibration()

    return run_idempotent("intel.evaluate", _key("eval", now, "%Y-%m-%d", force), fn)


def run_paper(force: bool = False) -> str:
    from argus.portfolio import paper

    now = datetime.now(timezone.utc)
    return run_idempotent("trade.paper_daily", _key("paper", now, "%Y-%m-%d", force), paper.daily_run)


def run_risk_check(force: bool = False) -> str:
    from argus.risk import engine as risk

    now = datetime.now(timezone.utc)
    return run_idempotent("risk.daily_check", _key("risk", now, "%Y-%m-%dT%H", force), risk.daily_portfolio_check)


def run_agents(force: bool = False) -> str:
    from argus.intelligence import agents

    now = datetime.now(timezone.utc)
    return run_idempotent("intel.agents", _key("agents", now, "%Y-%m-%d", force), agents.run_cycle)


def run_backtests(force: bool = False) -> str:
    from argus.quant import backtest

    now = datetime.now(timezone.utc)
    return run_idempotent("quant.backtests", _key("bt", now, "%Y-%W", force), backtest.run_backtests)


def run_rd(force: bool = False) -> str:
    from argus.rd import hypotheses as rd

    now = datetime.now(timezone.utc)

    def fn():
        from argus.db.session import SessionLocal

        with SessionLocal() as s:
            rd.generate_hypotheses(s)
            rd.run_experiments(s)
            s.commit()

    return run_idempotent("rd.cycle", _key("rd", now, "%Y-%W", force), fn)


def run_aie(force: bool = False) -> str:
    """ARGUS 2.0 自主智能引擎（AIE）每日循环：观察→事件检测→发现→评估→计划→反思→评分→改进→简报。"""
    from argus.autonomous_intelligence import orchestrator

    now = datetime.now(timezone.utc)
    return run_idempotent("aie.cycle", _key("aie", now, "%Y-%m-%d", force), lambda: orchestrator.run_cycle(force=force))


def run_heartbeat(force: bool = False) -> str:
    """运维心跳：巡检数据源/任务失败，落库告警，可选 Telegram 推送。"""
    from argus.ops import heartbeat

    now = datetime.now(timezone.utc)
    return run_idempotent("ops.heartbeat", _key("hb", now, "%Y-%m-%dT%H:%M", force), heartbeat.check)


CATCHUP = [
    run_fred,
    run_equity,
    run_stock_outlook,
    run_us_equity,
    run_crypto_klines,
    run_crypto_derivatives,
    run_coingecko,
    run_polymarket,
    run_news,
    run_metals,
    run_quality,
    run_storage_status,
    run_risk_check,
    run_evaluate,
    run_predictions,
    run_paper,
    run_agents,
    run_rd,
    run_aie,
    run_publish,
    run_backup,
    run_heartbeat,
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
        run_equity_intraday,
        CronTrigger(day_of_week="mon-fri", hour="13-21", minute="*/15"),
        id="job.equity_intraday",
        replace_existing=True,
    )
    sched.add_job(
        run_stock_outlook, CronTrigger(hour=22, minute=50), id="job.stock_outlook", replace_existing=True
    )
    sched.add_job(
        run_us_equity, CronTrigger(hour=23, minute=15), id="job.us_equity", replace_existing=True
    )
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
    sched.add_job(run_publish, IntervalTrigger(minutes=15), id="job.publish", replace_existing=True)
    sched.add_job(
        run_backup, CronTrigger(hour=16, minute=0), id="job.backup", replace_existing=True
    )
    sched.add_job(run_quality, IntervalTrigger(hours=1), id="job.quality", replace_existing=True)
    sched.add_job(run_storage_status, IntervalTrigger(hours=1), id="job.storage", replace_existing=True)
    # 智能管道：预测 → 评估 → 纸面交易 → 风控 → Agent 日报（UTC 顺序错峰）
    sched.add_job(run_predictions, CronTrigger(hour=23, minute=0), id="job.predictions", replace_existing=True)
    sched.add_job(run_evaluate, CronTrigger(hour=23, minute=30), id="job.evaluate", replace_existing=True)
    sched.add_job(run_paper, CronTrigger(hour=23, minute=45), id="job.paper", replace_existing=True)
    sched.add_job(run_risk_check, IntervalTrigger(hours=1), id="job.risk_check", replace_existing=True)
    sched.add_job(run_backtests, CronTrigger(day_of_week="sun", hour=2, minute=0), id="job.backtests", replace_existing=True)
    sched.add_job(run_agents, CronTrigger(hour=0, minute=30), id="job.agents", replace_existing=True)
    sched.add_job(run_aie, CronTrigger(hour=1, minute=15), id="job.aie", replace_existing=True)
    sched.add_job(run_rd, CronTrigger(day_of_week="sat", hour=3, minute=0), id="job.rd", replace_existing=True)
    sched.add_job(run_heartbeat, IntervalTrigger(minutes=15), id="job.heartbeat", replace_existing=True)
