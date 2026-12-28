"""EVALUATE 阶段：Prediction Accountability Engine。

复用 argus.prediction.evaluate（到期对账 + 校准桶），并汇总真实问责统计：
按模型的命中率 / Brier、到期未评估（结算数据缺失）数量、校准偏差。
predictions / prediction_evaluations 均为 append-only，本模块只读 + 追加评估，绝不改写历史。
"""

import logging

from sqlalchemy import text

from argus.db.session import SessionLocal
from argus.prediction import evaluate as eval_mod

log = logging.getLogger("argus.aie.prediction_evaluation")


def accountability_summary(s) -> dict:
    by_model = [
        {"model_id": r.model_id, "n_evaluated": r.n, "hits": r.hits,
         "hit_rate": round(r.hits / r.n, 4) if r.n else None, "mean_brier": r.mb}
        for r in s.execute(
            text(
                "select p.model_id, count(*) n, "
                "sum(case when e.directional_hit then 1 else 0 end) hits, "
                "round(avg(e.brier)::numeric, 4) mb "
                "from predictions p join prediction_evaluations e on e.prediction_id = p.prediction_id "
                "where e.brier is not null group by p.model_id"
            )
        )
    ]
    totals = s.execute(
        text(
            "select count(*) total, "
            "sum(case when expires_at < now() then 1 else 0 end) expired, "
            "sum(case when expires_at >= now() then 1 else 0 end) pending "
            "from predictions"
        )
    ).one()
    evaluated = s.execute(text("select count(*) from prediction_evaluations")).scalar_one()
    expiring_7d = s.execute(
        text("select count(*) from predictions where expires_at between now() and now() + interval '7 days'")
    ).scalar_one()
    return {
        "by_model": by_model,
        "total": totals.total,
        "expired": int(totals.expired or 0),
        "pending": int(totals.pending or 0),
        "evaluated": evaluated,
        "expired_not_evaluated": max(0, int(totals.expired or 0) - evaluated),
        "expiring_within_7d": expiring_7d,
    }


def calibration_gaps(s) -> list[dict]:
    """最新一轮校准桶中 |mean_pred - mean_actual| ≥ 0.15 且 n ≥ 10 的偏差（真实数据）。"""
    rows = s.execute(
        text(
            "select model_id, horizon, prob_bucket, n, mean_pred, mean_actual from calibration_buckets "
            "where computed_at > now() - interval '8 days' and n >= 10 "
            "and abs(mean_pred - mean_actual) >= 0.15 order by abs(mean_pred - mean_actual) desc limit 20"
        )
    ).all()
    return [
        {"model_id": r.model_id, "horizon": r.horizon, "bucket": r.prob_bucket,
         "n": r.n, "mean_pred": r.mean_pred, "mean_actual": r.mean_actual,
         "gap": round(abs(r.mean_pred - r.mean_actual), 4)}
        for r in rows
    ]


def run_accountability() -> dict:
    """执行到期评估 + 校准，再汇总问责统计。数据不足时如实报告 0。"""
    eval_stats = eval_mod.evaluate_expired()
    cal_stats = eval_mod.compute_calibration()
    with SessionLocal() as s:
        summary = accountability_summary(s)
        gaps = calibration_gaps(s)
    out = {"evaluate": eval_stats, "calibration": cal_stats, "summary": summary, "calibration_gaps": gaps}
    log.info("accountability: evaluated=%d unresolved=%d gaps=%d",
             eval_stats.get("evaluated", 0), eval_stats.get("unresolved", 0), len(gaps))
    return out
