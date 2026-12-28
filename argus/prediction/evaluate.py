"""预测评估：到期预测对账（不可篡改）、Brier/对数损失、校准桶。"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal
from argus.quant.backtest import load_bars

log = logging.getLogger("argus.prediction.evaluate")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def evaluate_expired() -> dict:
    stats = {"evaluated": 0, "unresolved": 0}
    with SessionLocal() as s:
        rows = s.execute(
            text(
                "select p.prediction_id, p.asset_id, p.direction, p.probability, p.reference_price, "
                "p.target_price, p.horizon, p.expires_at, a.symbol, a.asset_class "
                "from predictions p join assets a on a.asset_id = p.asset_id "
                "left join prediction_evaluations e on e.prediction_id = p.prediction_id "
                "where p.expires_at < now() and e.eval_id is null "
                "order by p.expires_at limit 200"
            )
        ).all()

        for r in rows:
            actual_price = None
            actual_outcome = None

            if r.asset_class == "polymarket":
                res = s.execute(
                    text("select resolved, outcome from polymarket_markets where condition_id like :cid"),
                    {"cid": r.symbol + "%"},
                ).one_or_none()
                if res and res.resolved:
                    actual_outcome = res.outcome or "resolved"
                    actual_price = 1.0 if (res.outcome or "").lower() in ("yes", "true") else 0.0
                else:
                    stats["unresolved"] += 1
                    continue
            else:
                df = load_bars(r.symbol)
                if df.empty:
                    stats["unresolved"] += 1
                    continue
                after = df[df["ts"] >= r.expires_at]
                pick = after.iloc[0] if not after.empty else df.iloc[-1]
                actual_price = float(pick["close"])
                if r.direction is not None and r.reference_price:
                    chg = actual_price / float(r.reference_price) - 1
                    actual_outcome = "up" if chg > 0.001 else ("down" if chg < -0.001 else "flat")
                elif r.target_price is not None:
                    actual_outcome = "level"

            brier = log_loss = abs_error = None
            hit = None
            if r.probability is not None and actual_outcome in ("up", "down", "flat", "resolved"):
                p = float(r.probability)
                if r.direction in ("up", "down"):
                    y = 1.0 if actual_outcome == r.direction else 0.0
                else:
                    y = 1.0 if actual_outcome in ("up", "resolved") else 0.0
                brier = round((p - y) ** 2, 6)
                pc = min(max(p, 1e-6), 1 - 1e-6)
                log_loss = round(-(y * __import__("math").log(pc) + (1 - y) * __import__("math").log(1 - pc)), 6)
                hit = bool(y == 1.0)
            if r.target_price is not None and actual_price is not None:
                abs_error = round(abs(actual_price - float(r.target_price)), 6)

            s.execute(
                text(
                    "insert into prediction_evaluations (prediction_id, actual_outcome, actual_price, brier, "
                    "log_loss, directional_hit, abs_error, status) "
                    "values (:pid, :outcome, :price, :brier, :ll, :hit, :ae, 'evaluated') "
                    "on conflict (prediction_id) do nothing"
                ),
                {
                    "pid": r.prediction_id, "outcome": actual_outcome, "price": actual_price,
                    "brier": brier, "ll": log_loss, "hit": hit, "ae": abs_error,
                },
            )
            stats["evaluated"] += 1
        s.commit()
    return stats


def compute_calibration() -> dict:
    """按模型 × horizon 分桶：预测概率 vs 实际频率。"""
    n = 0
    with SessionLocal() as s:
        combos = s.execute(
            text(
                "select distinct p.model_id, p.horizon from predictions p "
                "join prediction_evaluations e on e.prediction_id = p.prediction_id "
                "where p.probability is not null and e.brier is not null"
            )
        ).all()
        for model_id, horizon in combos:
            rows = s.execute(
                text(
                    "select p.probability, e.directional_hit from predictions p "
                    "join prediction_evaluations e on e.prediction_id = p.prediction_id "
                    "where p.model_id = :m and p.horizon = :h and e.directional_hit is not null"
                ),
                {"m": model_id, "h": horizon},
            ).all()
            if len(rows) < 5:
                continue
            buckets = {"0.0-0.2": [], "0.2-0.4": [], "0.4-0.6": [], "0.6-0.8": [], "0.8-1.0": []}
            for prob, hit in rows:
                p = float(prob)
                key = (
                    "0.0-0.2" if p < 0.2 else "0.2-0.4" if p < 0.4 else
                    "0.4-0.6" if p < 0.6 else "0.6-0.8" if p < 0.8 else "0.8-1.0"
                )
                buckets[key].append((p, 1.0 if hit else 0.0))
            for key, items in buckets.items():
                if not items:
                    continue
                s.execute(
                    text(
                        "insert into calibration_buckets (model_id, horizon, prob_bucket, n, mean_pred, mean_actual, period) "
                        "values (:m, :h, :b, :n, :mp, :ma, '{}'::jsonb)"
                    ),
                    {
                        "m": model_id, "h": horizon, "b": key, "n": len(items),
                        "mp": round(sum(i[0] for i in items) / len(items), 4),
                        "ma": round(sum(i[1] for i in items) / len(items), 4),
                    },
                )
                n += 1
        s.commit()
    return {"buckets": n}
