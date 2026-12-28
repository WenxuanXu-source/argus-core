"""PLAN 阶段：Autonomous Research Planner。

研究任务来源（规格 §7.1，按现有数据可实现的部分）：
1. 高重要性事件（importance ≥ 3，open 状态）→ 事件影响研究计划；
2. 模型校准偏差（calibration_gaps）→ 模型改进研究计划；
3. 相关性突变（cross_market novelty 事件）→ 跨市场研究计划。

每项计划带优先级 = importance/gap 派生分数；plan_id 内容寻址去重，绝不重复立项。
AIE 只提出计划，不直接改动生产模型或风控。
"""

import hashlib
import json
import logging

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.research_planning")


def _pid(*parts) -> str:
    return "plan_" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _insert_plan(s, plan_id: str, question: str, rationale: str, origin: str, origin_ref: str,
                 priority: float, payload: dict) -> bool:
    res = s.execute(
        text(
            "insert into research_plans (plan_id, question, rationale, origin, origin_ref, priority, payload) "
            "values (:p, :q, :r, :o, :ref, :pr, cast(:pl as jsonb)) on conflict (plan_id) do nothing"
        ),
        {"p": plan_id, "q": question, "r": rationale, "o": origin, "ref": origin_ref,
         "pr": round(float(priority), 3),
         "pl": json.dumps(payload, ensure_ascii=False, default=str)},
    )
    return (res.rowcount or 0) > 0


def plan_from_events(s) -> int:
    rows = s.execute(
        text(
            "select event_key, title, category, importance, related_assets, related_markets "
            "from detected_events "
            "where status = 'open' and importance >= 3 and category <> 'cross_market' "
            "and detected_at > now() - interval '7 days' "
            "order by importance desc limit 20"
        )
    ).all()
    created = 0
    for r in rows:
        assets = list(r.related_assets or [])
        q = (f"事件「{r.title[:120]}」对 {('、'.join(assets[:4])) if assets else '相关市场'} "
             f"的实际影响是否与事前判断一致？")
        if _insert_plan(
            s, _pid("event", r.event_key), q,
            f"high-importance event ({r.category}, importance={r.importance})",
            "event", r.event_key, float(r.importance or 3),
            {"related_assets": assets, "related_markets": list(r.related_markets or [])},
        ):
            created += 1
            s.execute(
                text("update detected_events set status = 'researching' where event_key = :k and status = 'open'"),
                {"k": r.event_key},
            )
    return created


def plan_from_calibration(s, gaps: list[dict]) -> int:
    created = 0
    for g in gaps[:10]:
        q = (f"模型 {g['model_id']}（horizon={g['horizon']}）在概率桶 {g['bucket']} 的校准偏差 "
             f"{g['gap']}（n={g['n']}）来源是什么？应如何修正？")
        if _insert_plan(
            s, _pid("calib", g["model_id"], g["horizon"], g["bucket"]), q,
            "calibration gap from prediction_evaluations", "model_drift",
            f"{g['model_id']}:{g['horizon']}:{g['bucket']}", 3.0 + g["gap"], g,
        ):
            created += 1
    return created


def plan_from_correlations(s) -> int:
    rows = s.execute(
        text(
            "select event_key, title, importance, related_assets, payload from detected_events "
            "where kind = 'novelty' and category = 'cross_market' and status = 'open' "
            "and detected_at > now() - interval '7 days' limit 10"
        )
    ).all()
    created = 0
    for r in rows:
        if _insert_plan(
            s, _pid("corr", r.event_key),
            f"跨市场关系变化「{r.title[:120]}」是统计假象还是结构性变化？",
            "correlation regime change detected by information_discovery",
            "discovery", r.event_key, float(r.importance or 3),
            {"related_assets": list(r.related_assets or []), "payload": r.payload},
        ):
            created += 1
    return created


def plan(calibration_gaps: list[dict] | None = None) -> dict:
    from argus.autonomous_intelligence.prediction_evaluation import calibration_gaps as _gaps

    with SessionLocal() as s:
        gaps = calibration_gaps if calibration_gaps is not None else _gaps(s)
        n_events = plan_from_events(s)
        n_calib = plan_from_calibration(s, gaps)
        n_corr = plan_from_correlations(s)
        s.commit()
    out = {"from_events": n_events, "from_calibration": n_calib, "from_correlations": n_corr}
    log.info("research plans created: %s", out)
    return out
