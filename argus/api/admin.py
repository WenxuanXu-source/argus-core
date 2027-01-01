"""管理端：本地 REST API（127.0.0.1）+ 静态单页 UI，挂在 /admin。

只读端点供查看；动作端点（运行任务、kill switch、发布、备份）显式记录 actor。
UI 为 vanilla HTML/JS，随 Core 一起服务，不对外发布。
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.admin")

router = APIRouter(prefix="/admin")

UI_DIR = Path(__file__).parent / "admin_ui"


def _rows(s, sql: str, params: dict | None = None) -> list[dict]:
    res = s.execute(text(sql), params or {})
    cols = list(res.keys())
    out = []
    for r in res.all():
        out.append({c: _ser(v) for c, v in zip(cols, r)})
    return out


def _ser(v):
    if isinstance(v, (datetime,)):
        return v.isoformat()
    if isinstance(v, Path):
        return str(v)
    return v


@router.get("/", include_in_schema=False)
def admin_index() -> FileResponse:
    return FileResponse(UI_DIR / "index.html")


@router.get("/api/overview")
def overview() -> dict:
    with SessionLocal() as s:
        counts = {}
        for table in ("assets", "market_bars", "macro_observations", "polymarket_markets",
                      "polymarket_prices", "news_items", "predictions", "prediction_evaluations",
                      "trades", "positions", "portfolio_snapshots", "agent_runs", "backtest_runs",
                      "research_hypotheses", "experiments", "tasks"):
            try:
                counts[table] = s.execute(text(f"select count(*) from {table}")).scalar_one()
            except Exception:
                counts[table] = None
        health = _rows(s, """
            select distinct on (source_id) source_id, status, last_update, missing
            from source_health order by source_id, checked_at desc
        """)
        ks = _rows(s, "select armed, triggered_at, trigger_reason from kill_switch_state where id=1")
        gate = _rows(s, "select enabled from live_trading_gate where id=1")
        jobs = _rows(s, """
            select kind, status, started_at, finished_at
            from tasks order by started_at desc limit 15
        """)
    return {
        "time": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "source_health": health,
        "kill_switch": ks[0] if ks else None,
        "live_trading_gate": gate[0] if gate else None,
        "recent_tasks": jobs,
    }


@router.get("/api/agents")
def agents() -> dict:
    with SessionLocal() as s:
        agents_list = _rows(s, "select agent_id, name, role, status from agents order by agent_id")
        runs = _rows(s, """
            select distinct on (agent_id) run_id, agent_id, task, started_at, finished_at, status, output_ref
            from agent_runs order by agent_id, started_at desc
        """)
        recent = _rows(s, """
            select run_id, agent_id, task, status, started_at, finished_at,
                   left(coalesce(log,''), 600) as log_excerpt
            from agent_runs order by started_at desc limit 25
        """)
    return {"agents": agents_list, "latest_run_per_agent": runs, "recent_runs": recent}


@router.get("/api/predictions")
def predictions() -> dict:
    with SessionLocal() as s:
        recent = _rows(s, """
            select p.prediction_id, a.symbol, p.prediction_time, p.direction, p.probability,
                   p.target_price, p.horizon, p.model_id, p.model_version, p.expires_at, p.rationale
            from predictions p left join assets a on a.asset_id = p.asset_id
            order by p.prediction_time desc limit 40
        """)
        evals = _rows(s, """
            select e.prediction_id, a.symbol, p.model_id, e.brier, e.log_loss,
                   e.directional_hit, e.actual_outcome, e.evaluated_at
            from prediction_evaluations e
            join predictions p on p.prediction_id = e.prediction_id
            left join assets a on a.asset_id = p.asset_id
            order by e.evaluated_at desc limit 40
        """)
        by_model = _rows(s, """
            select p.model_id, count(*) n,
                   round(avg(e.brier)::numeric, 4) mean_brier,
                   sum(case when e.directional_hit then 1 else 0 end) hits
            from predictions p join prediction_evaluations e on e.prediction_id = p.prediction_id
            where e.brier is not null group by p.model_id
        """)
        calibration = _rows(s, """
            select model_id, horizon, prob_bucket, n, mean_pred, mean_actual
            from calibration_buckets order by model_id, prob_bucket
        """)
    return {"recent": recent, "evaluations": evals, "by_model": by_model, "calibration": calibration}


@router.get("/api/trades")
def trades() -> dict:
    with SessionLocal() as s:
        recent = _rows(s, """
            select t.trade_id, a.symbol, t.side, t.qty, t.price, t.fee, t.slippage,
                   t.realized_pnl, t.rationale, t.ts as executed_at, t.strategy_id
            from trades t left join assets a on a.asset_id = t.asset_id
            order by t.executed_at desc limit 50
        """)
        positions = _rows(s, """
            select p.asset_id, a.symbol, p.qty, p.avg_cost, p.updated_at
            from positions p left join assets a on a.asset_id = p.asset_id
            where p.qty > 0 order by p.updated_at desc
        """)
    return {"recent": recent, "positions": positions}


@router.get("/api/portfolio")
def portfolio() -> dict:
    with SessionLocal() as s:
        snaps = _rows(s, """
            select ts, nav, cash, exposure, drawdown, volatility, sharpe, weights
            from portfolio_snapshots where portfolio_id = 'paper_main'
            order by ts desc limit 120
        """)
    return {"portfolio_id": "paper_main", "snapshots": list(reversed(snaps))}


@router.get("/api/risk")
def risk() -> dict:
    with SessionLocal() as s:
        limits = _rows(s, "select limit_key, value, description from risk_limits order by limit_key")
        ks = _rows(s, "select armed, triggered_at, trigger_reason, policy_snapshot from kill_switch_state where id=1")
        events = _rows(s, """
            select ts, severity, rule, detail, action_taken from risk_events order by ts desc limit 30
        """)
        gate = _rows(s, "select enabled, updated_at from live_trading_gate where id=1")
    return {"limits": limits, "kill_switch": ks[0] if ks else None,
            "events": events, "live_trading_gate": gate[0] if gate else None}


@router.get("/api/models")
def models() -> dict:
    with SessionLocal() as s:
        models_list = _rows(s, "select model_id, name, family, task, status from models order by model_id")
        versions = _rows(s, """
            select model_id, version, trained_at, train_window, oos_metrics
            from model_versions order by trained_at desc limit 20
        """)
        backtests = _rows(s, """
            select run_id, strategy_id, mode, period, metrics, ran_at
            from backtest_runs order by ran_at desc limit 30
        """)
    return {"models": models_list, "versions": versions, "backtests": backtests}


@router.get("/api/research")
def research() -> dict:
    with SessionLocal() as s:
        hyps = _rows(s, """
            select research_id, question, hypothesis, status, created_by, created_at
            from research_hypotheses order by created_at desc limit 20
        """)
        exps = _rows(s, """
            select experiment_id, research_id, status, conclusion, results, limitations, ran_at
            from experiments order by ran_at desc limit 20
        """)
    return {"hypotheses": hyps, "experiments": exps}


@router.get("/api/aie")
def aie() -> dict:
    """ARGUS 2.0 自主智能引擎状态：事件、研究计划、反思、评分卡、知识图谱、改进提案、每日简报。"""
    with SessionLocal() as s:
        events = _rows(s, """
            select event_key, title, category, kind, importance, confidence, status,
                   related_assets, source, detected_at
            from detected_events order by detected_at desc limit 40
        """)
        plans = _rows(s, """
            select plan_id, question, origin, priority, status, created_at
            from research_plans order by priority desc, created_at desc limit 25
        """)
        reflections = _rows(s, """
            select period, kind, summary, narrative, findings, created_at
            from reflections order by created_at desc limit 10
        """)
        scorecards = _rows(s, """
            select agent_id, period, score, metrics from agent_scorecards
            where period = (select max(period) from agent_scorecards)
            order by score desc nulls last
        """)
        edges = _rows(s, """
            select src_type, src_id, relation, dst_type, dst_id, confidence, status, evidence, created_at
            from knowledge_graph_edges order by created_at desc limit 30
        """)
        improvements = _rows(s, """
            select kind, proposal, priority, status, evidence, created_at
            from improvement_actions order by priority desc, created_at desc limit 25
        """)
        brief = _rows(s, """
            select brief_date, created_at, narrative, brief from daily_briefs
            order by brief_date desc limit 1
        """)
    return {"events": events, "research_plans": plans, "reflections": reflections,
            "scorecards": scorecards, "knowledge_edges": edges, "improvements": improvements,
            "daily_brief": brief[0] if brief else None}


class RunJobReq(BaseModel):
    job: str


ALLOWED_JOBS = {
    "fred", "equity", "equity_intraday", "us_equity", "crypto_klines", "crypto_derivatives", "coingecko", "polymarket",
    "news", "metals", "publish", "backup", "quality", "storage",
    "agents", "predictions", "stock_outlook", "evaluate", "paper", "risk_check", "backtests", "rd", "aie",
    "heartbeat",
}


@router.get("/api/notifications")
def notifications() -> dict:
    with SessionLocal() as s:
        rows = _rows(s, """
            select notification_id, ts, severity, channel, payload, delivered_at
            from notifications order by ts desc limit 50
        """)
        unresolved = s.execute(text(
            "select count(*) from notifications where delivered_at is null"
        )).scalar_one()
    return {"notifications": rows, "undelivered": unresolved}


@router.post("/api/run-job")
def run_job(req: RunJobReq) -> dict:
    if req.job not in ALLOWED_JOBS:
        raise HTTPException(400, f"unknown job: {req.job}")
    from argus.scheduler import jobs

    fn = getattr(jobs, f"run_{req.job}", None)
    if fn is None:
        raise HTTPException(400, f"job function missing: run_{req.job}")
    try:
        result = fn(force=True)
        return {"job": req.job, "result": result}
    except Exception as exc:
        log.exception("manual job %s failed", req.job)
        raise HTTPException(500, str(exc)[:500])


class KillSwitchReq(BaseModel):
    action: str  # engage | disengage
    reason: str = ""
    operator: str = "admin_ui"


@router.post("/api/kill-switch")
def kill_switch(req: KillSwitchReq) -> dict:
    from argus.risk import engine as risk

    if req.action == "engage":
        risk.engage_kill_switch(req.reason or "manual engage from admin", actor=req.operator)
        return {"armed": True}
    if req.action == "disengage":
        if not req.operator:
            raise HTTPException(400, "operator required to disengage")
        risk.disengage_kill_switch(req.operator)
        return {"armed": False}
    raise HTTPException(400, "action must be engage or disengage")
