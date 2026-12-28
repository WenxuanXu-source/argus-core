"""预测实验室：生成可检验的预测（不可篡改记录）。

基线模型（诚实标注，禁止夸大）：
- momentum_logistic：日收益特征上的 L2 逻辑回归（7 日方向）
- ar1_macro：AR(1) 均值回复（DGS10 30 日水平）
- polymarket_shrunk：市场隐含概率向 0.5 收缩（校准基线）

数据不足时跳过，绝不虚构预测。
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import text

from argus.collectors.base import upsert_asset
from argus.db.session import SessionLocal
from argus.quant.backtest import load_bars

log = logging.getLogger("argus.prediction")

MODEL_DATE = "2026-12-28"

MODELS = [
    ("momentum_logistic", "Momentum Logistic (L2)", "logistic_regression", "direction_7d"),
    ("ar1_macro", "AR(1) Macro Level", "ar1", "level_30d"),
    ("polymarket_shrunk", "Polymarket Shrunk Baseline", "shrinkage", "market_probability"),
]

DIRECTION_TARGETS = [
    ("BTCUSDT", "crypto", 7),
    ("ETHUSDT", "crypto", 7),
    ("SPY", "equity", 5),
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_models() -> None:
    with SessionLocal() as s:
        for mid, name, family, task in MODELS:
            s.execute(
                text(
                    "insert into models (model_id, name, family, task, status) "
                    "values (:m, :n, :f, :t, 'challenger') on conflict (model_id) do nothing"
                ),
                {"m": mid, "n": name, "f": family, "t": task},
            )
        s.commit()


def _register_version(s, model_id: str, params: dict, window: dict, oos: dict | None = None) -> str:
    version = f"v{MODEL_DATE}"
    s.execute(
        text(
            "insert into model_versions (model_id, version, trained_at, train_window, params, oos_metrics) "
            "values (:m, :v, now(), cast(:w as jsonb), cast(:p as jsonb), cast(:o as jsonb)) "
            "on conflict (model_id, version) do update set params = excluded.params, trained_at = now()"
        ),
        {
            "m": model_id, "v": version,
            "w": json.dumps(window, default=str), "p": json.dumps(params, default=str),
            "o": json.dumps(oos or {}, default=str),
        },
    )
    return version


def _logistic_fit(X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 400) -> np.ndarray:
    n, d = X.shape
    w = np.zeros(d)
    lr = 0.1
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-np.clip(X @ w, -30, 30)))
        grad = X.T @ (p - y) / n + l2 * w / n
        w -= lr * grad
    return w


def _features(close: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """X: [r1, r5, vol20, sma20_ratio]；y: 未来 7 日收益 > 0。"""
    rets = np.diff(close) / close[:-1]
    rows_x, rows_y = [], []
    for i in range(25, len(close) - 7):
        r1 = close[i] / close[i - 1] - 1
        r5 = close[i] / close[i - 5] - 1
        vol20 = float(np.std(rets[max(0, i - 20) : i]))
        sma20 = float(np.mean(close[max(0, i - 20) : i]))
        future = close[i + 7] / close[i] - 1
        rows_x.append([r1 * 100, r5 * 100, vol20 * 100, (close[i] / sma20 - 1) * 100])
        rows_y.append(1.0 if future > 0 else 0.0)
    return np.array(rows_x), np.array(rows_y)


def generate() -> dict:
    ensure_models()
    stats = {"predictions": 0, "skipped": 0}
    version_cache: dict[str, str] = {}

    with SessionLocal() as s:
        # 1) 方向预测（逻辑回归）
        for symbol, asset_class, horizon_days in DIRECTION_TARGETS:
            df = load_bars(symbol)
            if len(df) < 200:
                stats["skipped"] += 1
                log.info("skip %s: only %d bars (<200)", symbol, len(df))
                continue
            close = df["close"].values
            X, y = _features(close)
            if len(X) < 100:
                stats["skipped"] += 1
                continue
            cut = int(len(X) * 0.75)
            w = _logistic_fit(X[:cut], y[:cut])
            p_in = 1.0 / (1.0 + np.exp(-np.clip(X[:cut] @ w, -30, 30)))
            acc = float(np.mean((p_in > 0.5).astype(float) == y[:cut]))
            version = _register_version(
                s, "momentum_logistic",
                {"coef": w.tolist(), "l2": 1.0, "features": ["r1", "r5", "vol20", "sma20_ratio"], "symbol": symbol},
                {"symbol": symbol, "n_train": int(cut), "n_total": len(X)},
                {"in_sample_acc": round(acc, 4)},
            )
            version_cache[(symbol, horizon_days)] = version

            x_now = np.array([[
                (close[-1] / close[-2] - 1) * 100,
                (close[-1] / close[-6] - 1) * 100,
                float(np.std(np.diff(close[-21:]) / close[-21:-1])) * 100,
                (close[-1] / float(np.mean(close[-20:])) - 1) * 100,
            ]])
            prob_up = float(1.0 / (1.0 + np.exp(-np.clip(x_now @ w, -30, 30))[0]))
            direction = "up" if prob_up > 0.55 else ("down" if prob_up < 0.45 else "flat")

            asset_id = s.execute(
                text("select asset_id from assets where symbol = :sym limit 1"), {"sym": symbol}
            ).scalar_one()
            _insert_prediction(
                s,
                asset_id=asset_id,
                direction=direction,
                probability=round(prob_up, 4),
                reference_price=float(close[-1]),
                horizon=f"{horizon_days}d",
                model_id="momentum_logistic",
                model_version=version,
                data_timestamp=df["ts"].iloc[-1],
                confidence=round(abs(prob_up - 0.5) * 2, 4),
                rationale=f"L2 logistic on [r1,r5,vol20,sma20_ratio]; in-sample acc {round(acc, 3)}; baseline model, not investment advice",
                inputs_snapshot={"features": x_now[0].tolist(), "coef": w.tolist()},
                expires_at=utcnow() + timedelta(days=horizon_days),
            )
            stats["predictions"] += 1

        # 2) AR(1) 宏观水平预测（DGS10，30 日）
        row = s.execute(
            text(
                "select obs_date, value from macro_observations where series_id = 'DGS10' "
                "and vintage_date = (select max(vintage_date) from macro_observations where series_id='DGS10' and obs_date=macro_observations.obs_date) "
                "order by obs_date desc limit 250"
            )
        ).all()
        if len(row) >= 100:
            vals = np.array([float(r.value) for r in row[::-1]])
            mu = float(np.mean(vals))
            phi = float(np.corrcoef(vals[:-1], vals[1:])[0, 1])
            last = float(vals[-1])
            forecast = mu + (phi**30) * (last - mu)  # 约 30 个交易日
            asset_id = upsert_asset("DGS10", "macro", "10-Year Treasury Constant Maturity Rate", exchange="FRED")
            version = _register_version(
                s, "ar1_macro",
                {"phi": round(phi, 4), "mu": round(mu, 4), "series": "DGS10"},
                {"n": len(vals), "start": str(row[-1].obs_date), "end": str(row[0].obs_date)},
            )
            _insert_prediction(
                s,
                asset_id=asset_id,
                direction="up" if forecast > last else "down",
                probability=None,
                reference_price=last,
                target_price=round(forecast, 4),
                expected_return=None,
                horizon="30d",
                model_id="ar1_macro",
                model_version=version,
                data_timestamp=datetime.combine(row[0].obs_date, datetime.min.time(), tzinfo=timezone.utc),
                confidence=round(abs(phi), 4),
                rationale=f"AR(1): phi={round(phi, 3)}, mu={round(mu, 3)}%; 30-trading-day mean-reversion level forecast",
                inputs_snapshot={"last": last, "phi": phi, "mu": mu},
                expires_at=utcnow() + timedelta(days=42),
            )
            stats["predictions"] += 1
        else:
            stats["skipped"] += 1

        # 3) Polymarket 收缩基线（top 10 市场）——Python 侧 join，兼容 tokens 为数组或双重编码字符串
        mk_rows = s.execute(
            text(
                "select condition_id, question, volume, tokens from polymarket_markets "
                "where resolved = false order by volume desc nulls last limit 40"
            )
        ).all()
        price_rows = s.execute(
            text(
                "select distinct on (token_id) token_id, probability, ts from polymarket_prices "
                "order by token_id, ts desc"
            )
        ).all()
        price_map = {r.token_id: (float(r.probability), r.ts) for r in price_rows}

        def _norm_tokens(raw) -> list[str]:
            if isinstance(raw, list):
                return [str(x) for x in raw]
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    return [str(x) for x in parsed] if isinstance(parsed, list) else []
                except json.JSONDecodeError:
                    return []
            return []

        markets = []
        for m in mk_rows:
            for tok in _norm_tokens(m.tokens):
                if tok in price_map:
                    prob, ts = price_map[tok]
                    markets.append((m.condition_id, m.question, tok, prob, ts))
                    break
            if len(markets) >= 10:
                break

        if markets:
            version = version_cache.get("poly") or _register_version(
                s, "polymarket_shrunk",
                {"shrink_factor": 0.9, "note": "p_model = 0.5 + 0.9*(p_market - 0.5)"},
                {"n_markets": len(markets)},
            )
            version_cache["poly"] = version
            for condition_id, question, token_id, p_market, ts in markets:
                p_model = 0.5 + 0.9 * (p_market - 0.5)
                asset_id = upsert_asset(condition_id[:20], "polymarket", question[:200], exchange="Polymarket")
                _insert_prediction(
                    s,
                    asset_id=asset_id,
                    direction=None,
                    probability=round(p_model, 4),
                    reference_price=p_market,
                    horizon="market_close",
                    model_id="polymarket_shrunk",
                    model_version=version,
                    data_timestamp=ts,
                    confidence=0.5,
                    rationale=f"market-implied {round(p_market, 3)} shrunk 10% toward 0.5; calibration baseline",
                    inputs_snapshot={"condition_id": condition_id, "token_id": token_id, "p_market": p_market},
                    expires_at=utcnow() + timedelta(days=90),
                )
                stats["predictions"] += 1
        else:
            stats["skipped"] += 1

        s.commit()
    return stats


def _insert_prediction(s, **kw) -> None:
    s.execute(
        text(
            "insert into predictions (asset_id, prediction_time, reference_price, direction, probability, "
            "target_price, expected_return, horizon, model_id, model_version, data_timestamp, confidence, "
            "rationale, inputs_snapshot, expires_at) "
            "values (:asset_id, now(), :reference_price, :direction, :probability, :target_price, "
            ":expected_return, :horizon, :model_id, :model_version, :data_timestamp, :confidence, "
            ":rationale, cast(:inputs_snapshot as jsonb), :expires_at)"
        ),
        {
            "target_price": None, "expected_return": None, "direction": None, "probability": None,
            "confidence": None, **kw, "inputs_snapshot": json.dumps(kw.get("inputs_snapshot", {}), default=str),
        },
    )
