"""SCORE 阶段：Agent Performance Evaluation（规格 §11）。

从 agent_runs 真实记录计算每个 Agent 近 7 日的完成率、错误率、平均运行时长，
写入 agent_scorecards（按 agent_id+period 唯一，重跑覆盖当日派生指标——非 append-only 表）。
Agent 评价只用于任务分配建议，不得修改任何 Agent 的权限或系统安全边界。
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.agent_evaluation")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def score_agents() -> dict:
    scored = 0
    with SessionLocal() as s:
        rows = s.execute(
            text(
                "select agent_id, count(*) n, "
                "sum(case when status='ok' then 1 else 0 end) ok, "
                "sum(case when status='error' then 1 else 0 end) err, "
                "round(avg(extract(epoch from (finished_at - started_at)))::numeric, 1) avg_runtime_s "
                "from agent_runs where started_at > now() - interval '7 days' "
                "group by agent_id order by agent_id"
            )
        ).all()
        for r in rows:
            n = int(r.n)
            completion = round(int(r.ok) / n, 4) if n else None
            error_rate = round(int(r.err) / n, 4) if n else None
            score = round(completion * 100, 1) if completion is not None else None
            metrics = {
                "runs_7d": n, "ok": int(r.ok), "error": int(r.err),
                "completion_rate": completion, "error_rate": error_rate,
                "avg_runtime_s": float(r.avg_runtime_s) if r.avg_runtime_s is not None else None,
            }
            s.execute(
                text(
                    "insert into agent_scorecards (agent_id, period, metrics, score) "
                    "values (:a, current_date, cast(:m as jsonb), :sc) "
                    "on conflict (agent_id, period) do update set metrics = excluded.metrics, "
                    "score = excluded.score, created_at = now()"
                ),
                {"a": r.agent_id, "m": json.dumps(metrics, ensure_ascii=False), "sc": score},
            )
            scored += 1
        s.commit()
    log.info("agent scorecards written: %d", scored)
    return {"scorecards": scored}
