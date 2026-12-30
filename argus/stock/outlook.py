"""Historical-analogue stock scenarios with walk-forward validation.

Only observed bars are used. Every generated outlook is stored in the existing
append-only predictions ledger so the normal expiry evaluator can score it.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import text

from argus.db.session import SessionLocal
from argus.prediction.lab import _insert_prediction
from argus.quant.backtest import load_bars

log = logging.getLogger("argus.stock.outlook")

MODEL_ID = "historical_analog"
METHOD_VERSION = "historical-analog-v1"
FOCUS_SYMBOLS = ("SOXL", "INTC", "ASML", "TSLA", "AAPL", "SNDK", "SPCX", "NVDA")
HORIZONS = (20, 60)
MIN_BARS = 260
MIN_NEIGHBOURS = 30
MAX_NEIGHBOURS = 60


def _feature(close: np.ndarray, i: int) -> np.ndarray | None:
    if i < 60 or i >= len(close):
        return None
    window = close[i - 60 : i + 1]
    if np.any(window <= 0):
        return None
    daily = np.diff(close[i - 20 : i + 1]) / close[i - 20 : i]
    peak = np.maximum.accumulate(window)
    return np.array([
        close[i] / close[i - 5] - 1,
        close[i] / close[i - 20] - 1,
        close[i] / close[i - 60] - 1,
        close[i] / np.mean(close[i - 19 : i + 1]) - 1,
        np.mean(close[i - 19 : i + 1]) / np.mean(close[i - 49 : i + 1]) - 1,
        np.std(daily) * np.sqrt(252),
        np.min(window / peak - 1),
    ], dtype=float)


def _scenario_distribution(returns: np.ndarray, weights: np.ndarray) -> list[dict]:
    weights = weights / weights.sum()
    scenarios = []
    for key, label, mask in (
        ("up", "上行（> +2%）", returns > 0.02),
        ("range", "區間（±2%）", (returns >= -0.02) & (returns <= 0.02)),
        ("down", "下行（< −2%）", returns < -0.02),
    ):
        scenarios.append({"key": key, "label": label, "probability": round(float(weights[mask].sum()), 4)})
    return scenarios


def analogue(close: np.ndarray, horizon: int, neighbours: int = MAX_NEIGHBOURS) -> dict | None:
    close = np.asarray(close, dtype=float)
    current = _feature(close, len(close) - 1)
    if current is None or len(close) < MIN_BARS + horizon:
        return None
    rows, futures = [], []
    for i in range(60, len(close) - horizon):
        feature = _feature(close, i)
        if feature is None:
            continue
        rows.append(feature)
        futures.append(close[i + horizon] / close[i] - 1)
    if len(rows) < MIN_NEIGHBOURS:
        return None
    x = np.asarray(rows)
    future = np.asarray(futures)
    median = np.median(x, axis=0)
    q25, q75 = np.percentile(x, [25, 75], axis=0)
    scale = np.maximum(q75 - q25, np.full(x.shape[1], 1e-4))
    distances = np.sqrt(np.mean(((x - current) / scale) ** 2, axis=1))
    count = min(neighbours, len(rows))
    nearest = np.argsort(distances)[:count]
    local_scale = max(float(np.median(distances[nearest])), 1e-6)
    weights = np.exp(-distances[nearest] / local_scale)
    selected = future[nearest]
    scenarios = _scenario_distribution(selected, weights)
    order = np.argsort(selected)
    sorted_values = selected[order]
    cumulative = np.cumsum(weights[order]) / weights.sum()

    def quantile(q: float) -> float:
        return float(sorted_values[min(np.searchsorted(cumulative, q), len(sorted_values) - 1)])

    probability_up = next(s["probability"] for s in scenarios if s["key"] == "up")
    probability_down = next(s["probability"] for s in scenarios if s["key"] == "down")
    probability_positive = round(float(weights[selected > 0].sum() / weights.sum()), 4)
    probability_negative = round(float(weights[selected < 0].sum() / weights.sum()), 4)
    median_return = quantile(0.5)
    return {
        "sample_size": int(count),
        "scenarios": scenarios,
        "probability_up": probability_up,
        "probability_down": probability_down,
        "probability_positive": probability_positive,
        "probability_negative": probability_negative,
        "median_return": round(median_return, 6),
        "lower_return": round(quantile(0.1), 6),
        "upper_return": round(quantile(0.9), 6),
        "direction": "up" if probability_up > max(probability_down, 1 - probability_up - probability_down)
        else "down" if probability_down > 1 - probability_up - probability_down else "flat",
    }


def walk_forward(close: np.ndarray, horizon: int) -> dict:
    close = np.asarray(close, dtype=float)
    last_test = len(close) - horizon
    first_test = max(MIN_BARS, last_test - 126)
    briers, hits = [], []
    for end in range(first_test, last_test, 7):
        result = analogue(close[: end + 1], horizon, neighbours=40)
        if result is None:
            continue
        actual = close[end + horizon] / close[end] - 1
        outcome = 1.0 if actual > 0 else 0.0
        probability = result["probability_positive"]
        briers.append((probability - outcome) ** 2)
        hits.append(float((probability >= 0.5) == bool(outcome)))
    if not briers:
        return {"test_n": 0, "passed": False}
    brier = float(np.mean(briers))
    accuracy = float(np.mean(hits))
    return {
        "test_n": len(briers),
        "brier": round(brier, 4),
        "directional_accuracy": round(accuracy, 4),
        "passed": len(briers) >= 12 and brier <= 0.26 and accuracy >= 0.5,
        "rule": "n>=12, brier<=0.26, directional_accuracy>=0.50",
    }


def _evidence(close: np.ndarray, spy_close: np.ndarray | None) -> dict:
    current = _feature(close, len(close) - 1)
    if current is None:
        return {}
    relative = None
    if spy_close is not None and len(spy_close) > 20 and len(close) > 20:
        relative = float((close[-1] / close[-21] - 1) - (spy_close[-1] / spy_close[-21] - 1))
    trend = "up" if close[-1] > np.mean(close[-20:]) > np.mean(close[-50:]) else (
        "down" if close[-1] < np.mean(close[-20:]) < np.mean(close[-50:]) else "mixed"
    )
    return {
        "trend": trend,
        "return_20": round(float(current[1]), 6),
        "return_60": round(float(current[2]), 6),
        "volatility_20": round(float(current[5]), 6),
        "drawdown_60": round(float(current[6]), 6),
        "relative_strength_20": None if relative is None else round(relative, 6),
    }


def _register_version(s, symbol: str, horizon: int, bars: int, validation: dict) -> str:
    version = f"{datetime.now(timezone.utc).date().isoformat()}-{symbol}-{horizon}d"
    s.execute(text(
        "insert into models (model_id, name, family, task, status) values "
        "(:id, 'Historical Analogue Scenarios', 'nonparametric', 'equity_scenarios', 'challenger') "
        "on conflict (model_id) do nothing"
    ), {"id": MODEL_ID})
    s.execute(text(
        "insert into model_versions (model_id, version, trained_at, train_window, params, oos_metrics) "
        "values (:id, :version, now(), cast(:window as jsonb), cast(:params as jsonb), cast(:oos as jsonb)) "
        "on conflict (model_id, version) do update set trained_at=now(), params=excluded.params, oos_metrics=excluded.oos_metrics"
    ), {
        "id": MODEL_ID, "version": version,
        "window": json.dumps({"symbol": symbol, "bars": bars}),
        "params": json.dumps({"horizon": horizon, "neighbours": MAX_NEIGHBOURS, "features": 7, "method": METHOD_VERSION}),
        "oos": json.dumps(validation),
    })
    return version


def generate() -> dict:
    stats = {"outlooks": 0, "actionable": 0, "withheld": 0}
    spy = load_bars("SPY")
    spy_close = None if spy.empty else spy["close"].to_numpy(dtype=float)
    with SessionLocal() as s:
        for symbol in FOCUS_SYMBOLS:
            frame = load_bars(symbol)
            if frame.empty:
                log.info("Stock outlook skipped: %s has no bars", symbol)
                stats["withheld"] += len(HORIZONS)
                continue
            close = frame["close"].to_numpy(dtype=float)
            asset_id = s.execute(text("select asset_id from assets where symbol=:symbol limit 1"), {"symbol": symbol}).scalar_one()
            evidence = _evidence(close, spy_close)
            for horizon in HORIZONS:
                result = analogue(close, horizon)
                validation = walk_forward(close, horizon)
                version = _register_version(s, symbol, horizon, len(close), validation)
                if result is None:
                    payload = {"status": "insufficient_data", "reason": f"有效日線不足（{len(close)} bars）或類比樣本少於 {MIN_NEIGHBOURS}", "validation": validation, "evidence": evidence}
                    _insert_prediction(s, asset_id=asset_id, reference_price=float(close[-1]), horizon=f"{horizon}d", model_id=MODEL_ID,
                                       model_version=version, data_timestamp=frame["ts"].iloc[-1], confidence=0,
                                       rationale=payload["reason"], inputs_snapshot=payload,
                                       expires_at=datetime.now(timezone.utc) + timedelta(days=int(horizon * 1.5)))
                    stats["withheld"] += 1
                    stats["outlooks"] += 1
                    continue
                passed = validation["passed"]
                scenarios = result["scenarios"]
                dominant = max(scenarios, key=lambda item: item["probability"])
                label = {"up": "歷史類偏上行", "down": "歷史類偏下行", "range": "歷史類偏區間", "flat": "歷史類比訊號分歧"}[result["direction"]]
                summary = (f"{result['sample_size']} 個歷史鄰近狀態中，主情境為{dominant['label']}；"
                           f"10%–90% 分位參考為 {result['lower_return']:+.1%} 至 {result['upper_return']:+.1%}。")
                payload = {
                    "status": "ok" if passed else "validation_failed",
                    "reason": None if passed else "樣本外 Brier 或方向命中率未通過門檻，因此不發布方向性結論",
                    "sample_size": result["sample_size"], "label": label, "summary": summary, "scenarios": scenarios, "evidence": evidence,
                    "validation": validation, "median_return": result["median_return"],
                    "lower_return": result["lower_return"], "upper_return": result["upper_return"],
                    "invalidation": "趨勢結構反轉、波動顯著離開歷史類比範圍，或後續到期評估顯著低於門檻",
                }
                direction = result["direction"] if passed and result["direction"] in ("up", "down") else None
                probability = result["probability_negative"] if direction == "down" else result["probability_positive"] if direction else None
                confidence = abs(probability - 0.5) * 2 if probability is not None else 0
                _insert_prediction(
                    s, asset_id=asset_id, reference_price=float(close[-1]), direction=direction,
                    probability=round(probability, 4) if probability is not None else None,
                    target_price=round(float(close[-1]) * (1 + result["median_return"]), 6) if passed else None,
                    expected_return=result["median_return"] if passed else None,
                    horizon=f"{horizon}d", model_id=MODEL_ID, model_version=version,
                    data_timestamp=frame["ts"].iloc[-1], confidence=round(confidence, 4),
                    rationale=summary if passed else payload["reason"], inputs_snapshot=payload,
                    expires_at=datetime.now(timezone.utc) + timedelta(days=int(horizon * 1.5)),
                )
                stats["outlooks"] += 1
                stats["actionable" if passed else "withheld"] += 1
        s.commit()
    return stats


def export_payload() -> dict:
    with SessionLocal() as s:
        rows = s.execute(text(
            "select distinct on (a.symbol, p.horizon) a.symbol, p.prediction_time, p.data_timestamp, "
            "p.horizon, p.model_version, p.inputs_snapshot "
            "from predictions p join assets a on a.asset_id=p.asset_id "
            "where p.model_id=:model and a.symbol = any(:symbols) "
            "order by a.symbol, p.horizon, p.prediction_time desc"
        ), {"model": MODEL_ID, "symbols": list(FOCUS_SYMBOLS)}).mappings().all()
    symbols = []
    for row in rows:
        payload = row["inputs_snapshot"] or {}
        if isinstance(payload, str):
            payload = json.loads(payload)
        symbols.append({
            "symbol": row["symbol"], "generated_at": row["prediction_time"].isoformat(),
            "as_of": row["data_timestamp"].isoformat() if row["data_timestamp"] else None,
            "horizon_days": int(row["horizon"].removesuffix("d")), "method_version": row["model_version"],
            **payload,
        })
    summaries = {}
    for horizon in HORIZONS:
        actionable = [item for item in symbols if item.get("status") == "ok" and item.get("horizon_days") == horizon]
        up = sum(item.get("label") == "歷史類偏上行" for item in actionable)
        down = sum(item.get("label") == "歷史類偏下行" for item in actionable)
        summaries[str(horizon)] = (
            f"{horizon} 日視角共有 {len(actionable)} 個標的通過樣本外檢核：{up} 個偏上行、{down} 個偏下行；"
            "其餘標的保留為無結論或訊號分歧。"
        )
    actionable = [item for item in symbols if item.get("status") == "ok" and item.get("horizon_days") == 20]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(), "method_version": METHOD_VERSION,
        "horizons": list(HORIZONS), "market": {"label": "歷史類比情境總覽", "summary": summaries["20"],
        "summaries": summaries, "sample_size": sum(item.get("sample_size", 0) for item in actionable)}, "symbols": symbols,
    }
