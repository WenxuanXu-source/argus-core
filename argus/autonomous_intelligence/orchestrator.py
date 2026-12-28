"""AIE Orchestrator：自主循环协调中心（规格 §2）。

OBSERVE → DETECT → DISCOVER → EVALUATE → PLAN → REFLECT → SCORE → IMPROVE → BRIEF

- 每个阶段经 run_idempotent 守护（每日一次；force=True 附加 manual 时间戳视为新任务）；
- COLLECT 由现有采集作业（scheduler.jobs.run_*）负责，AIE 不重复采集；
- AIE 不执行交易、不修改风控限额、不删除/改写预测（append-only 由数据库触发器强制）；
- 任一阶段失败不影响后续阶段（如实记录 error 状态）。
"""

import logging
from collections.abc import Callable
from datetime import datetime, timezone

from argus.scheduler.executor import run_idempotent

log = logging.getLogger("argus.aie.orchestrator")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _key(prefix: str, ts: datetime, force: bool) -> str:
    base = f"{prefix}_{ts.strftime('%Y-%m-%d')}"
    if force:
        base += f"_manual_{ts.strftime('%H%M%S')}"
    return base


def _stages() -> list[tuple[str, Callable[[], dict]]]:
    from argus.autonomous_intelligence import (
        agent_evaluation,
        event_detection,
        improvement_management,
        information_discovery,
        observation,
        prediction_evaluation,
        reports,
        research_planning,
        self_reflection,
    )

    return [
        ("observe", observation.observe),
        ("detect_events", event_detection.detect_events),
        ("discover", information_discovery.discover),
        ("evaluate_predictions", prediction_evaluation.run_accountability),
        ("plan_research", research_planning.plan),
        ("reflect", self_reflection.reflect),
        ("score_agents", agent_evaluation.score_agents),
        ("improve", improvement_management.propose_improvements),
        ("daily_brief", reports.build_daily_brief),
    ]


def run_cycle(force: bool = False) -> dict:
    """执行一轮完整 AIE 循环。返回 {stage: {status, ...counts}}。"""
    now = utcnow()
    results: dict = {"cycle_started_at": now.isoformat(), "force": force, "stages": {}}

    for name, fn in _stages():
        out: dict = {}

        def wrapped(fn=fn, out=out):
            res = fn()
            if isinstance(res, dict):
                out.update(res)

        try:
            status = run_idempotent(f"aie.{name}", _key(name, now, force), wrapped)
        except Exception as exc:  # run_idempotent 已兜底，这里防注册层异常
            log.exception("stage %s crashed", name)
            status = "error"
            out["error"] = str(exc)[:300]
        results["stages"][name] = {"status": status, **out}
        log.info("AIE stage %s → %s %s", name, status, out or "")

    ok = sum(1 for v in results["stages"].values() if v["status"] == "ok")
    results["stages_ok"] = ok
    results["stages_total"] = len(results["stages"])
    results["finished_at"] = utcnow().isoformat()
    return results
