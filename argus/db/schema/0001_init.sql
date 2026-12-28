-- ARGUS 初始 Schema v1
-- 原则：预测与交易 append-only；宏观保留 vintage；时序表按月分区（Phase 2 起自动建分区，default 分区兜底）

CREATE TABLE IF NOT EXISTS assets (
    asset_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symbol       TEXT NOT NULL,
    asset_class  TEXT NOT NULL CHECK (asset_class IN ('equity','crypto','polymarket','macro','fx','commodity','index')),
    name         TEXT NOT NULL DEFAULT '',
    exchange     TEXT NOT NULL DEFAULT '',
    meta         JSONB NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (symbol, asset_class, exchange)
);

CREATE TABLE IF NOT EXISTS market_bars (
    asset_id     BIGINT NOT NULL REFERENCES assets(asset_id),
    ts           TIMESTAMPTZ NOT NULL,
    open         DOUBLE PRECISION,
    high         DOUBLE PRECISION,
    low          DOUBLE PRECISION,
    close        DOUBLE PRECISION NOT NULL,
    volume       DOUBLE PRECISION,
    source       TEXT NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (asset_id, ts, source)
) PARTITION BY RANGE (ts);
CREATE TABLE IF NOT EXISTS market_bars_default PARTITION OF market_bars DEFAULT;
CREATE INDEX IF NOT EXISTS idx_market_bars_ts ON market_bars USING brin (ts);

CREATE TABLE IF NOT EXISTS crypto_derivatives (
    asset_id       BIGINT NOT NULL REFERENCES assets(asset_id),
    ts             TIMESTAMPTZ NOT NULL,
    funding_rate   DOUBLE PRECISION,
    open_interest  DOUBLE PRECISION,
    liquidations   DOUBLE PRECISION,
    basis          DOUBLE PRECISION,
    source         TEXT NOT NULL,
    collected_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (asset_id, ts, source)
) PARTITION BY RANGE (ts);
CREATE TABLE IF NOT EXISTS crypto_derivatives_default PARTITION OF crypto_derivatives DEFAULT;

CREATE TABLE IF NOT EXISTS polymarket_markets (
    condition_id TEXT PRIMARY KEY,
    question     TEXT NOT NULL,
    slug         TEXT NOT NULL DEFAULT '',
    tokens       JSONB NOT NULL DEFAULT '[]',
    liquidity    DOUBLE PRECISION,
    volume       DOUBLE PRECISION,
    end_date     TIMESTAMPTZ,
    resolved     BOOLEAN NOT NULL DEFAULT FALSE,
    outcome      TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS polymarket_prices (
    token_id     TEXT NOT NULL,
    ts           TIMESTAMPTZ NOT NULL,
    probability  DOUBLE PRECISION NOT NULL,
    bid          DOUBLE PRECISION,
    ask          DOUBLE PRECISION,
    spread       DOUBLE PRECISION,
    volume       DOUBLE PRECISION,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (token_id, ts)
) PARTITION BY RANGE (ts);
CREATE TABLE IF NOT EXISTS polymarket_prices_default PARTITION OF polymarket_prices DEFAULT;

CREATE TABLE IF NOT EXISTS macro_series (
    series_id  TEXT PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT '',
    units      TEXT NOT NULL DEFAULT '',
    source     TEXT NOT NULL DEFAULT 'FRED',
    meta       JSONB NOT NULL DEFAULT '{}'
);

-- vintage_date：本条观测所属的发布版本；历史预测只能使用 prediction_time 之前已发布的 vintage
CREATE TABLE IF NOT EXISTS macro_observations (
    series_id    TEXT NOT NULL REFERENCES macro_series(series_id),
    obs_date     DATE NOT NULL,
    value        DOUBLE PRECISION,
    release_date DATE,
    vintage_date DATE NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (series_id, obs_date, vintage_date)
);

CREATE TABLE IF NOT EXISTS news_items (
    news_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    url_hash     TEXT NOT NULL UNIQUE,
    url          TEXT NOT NULL,
    title        TEXT NOT NULL,
    source       TEXT NOT NULL,
    author       TEXT,
    published_at TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    category     TEXT,
    assets       TEXT[] NOT NULL DEFAULT '{}',
    sentiment    DOUBLE PRECISION,
    importance   SMALLINT CHECK (importance BETWEEN 0 AND 5),
    summary      TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_items (published_at);

CREATE TABLE IF NOT EXISTS data_sources (
    source_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    base_url    TEXT NOT NULL DEFAULT '',
    terms_note  TEXT NOT NULL DEFAULT '',
    enabled     BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS source_health (
    source_id    TEXT NOT NULL REFERENCES data_sources(source_id),
    checked_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    status       TEXT NOT NULL CHECK (status IN ('ok','degraded','down')),
    last_update  TIMESTAMPTZ,
    freshness_s  BIGINT,
    missing      INT NOT NULL DEFAULT 0,
    error_rate   DOUBLE PRECISION NOT NULL DEFAULT 0,
    api_usage    JSONB NOT NULL DEFAULT '{}',
    coverage     JSONB NOT NULL DEFAULT '{}',
    detail       TEXT,
    PRIMARY KEY (source_id, checked_at)
);

CREATE TABLE IF NOT EXISTS models (
    model_id   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    family     TEXT NOT NULL,
    task       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'experimental'
               CHECK (status IN ('experimental','challenger','champion','retired')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS model_versions (
    model_id      TEXT NOT NULL REFERENCES models(model_id),
    version       TEXT NOT NULL,
    artifact_path TEXT NOT NULL DEFAULT '',
    checksum      TEXT NOT NULL DEFAULT '',
    trained_at    TIMESTAMPTZ,
    train_window  JSONB NOT NULL DEFAULT '{}',
    params        JSONB NOT NULL DEFAULT '{}',
    oos_metrics   JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (model_id, version)
);

CREATE TABLE IF NOT EXISTS model_evaluations (
    eval_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_id    TEXT NOT NULL,
    version     TEXT NOT NULL,
    period      JSONB NOT NULL DEFAULT '{}',
    metrics     JSONB NOT NULL DEFAULT '{}',
    benchmark_comparison JSONB NOT NULL DEFAULT '{}',
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (model_id, version) REFERENCES model_versions(model_id, version)
);

-- 预测：不可篡改。更新预测 = 新 prediction_id + supersedes 链接
CREATE TABLE IF NOT EXISTS predictions (
    prediction_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    asset_id        BIGINT NOT NULL REFERENCES assets(asset_id),
    prediction_time TIMESTAMPTZ NOT NULL DEFAULT now(),
    reference_price DOUBLE PRECISION,
    direction       TEXT CHECK (direction IN ('up','down','flat')),
    probability     DOUBLE PRECISION CHECK (probability BETWEEN 0 AND 1),
    target_price    DOUBLE PRECISION,
    expected_return DOUBLE PRECISION,
    horizon         TEXT NOT NULL,
    model_id        TEXT NOT NULL,
    model_version   TEXT NOT NULL,
    data_timestamp  TIMESTAMPTZ NOT NULL,
    confidence      DOUBLE PRECISION,
    rationale       TEXT NOT NULL DEFAULT '',
    inputs_snapshot JSONB NOT NULL DEFAULT '{}',
    supersedes      BIGINT REFERENCES predictions(prediction_id),
    expires_at      TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (model_id, model_version) REFERENCES model_versions(model_id, version)
);
CREATE INDEX IF NOT EXISTS idx_predictions_asset ON predictions (asset_id, prediction_time);
CREATE INDEX IF NOT EXISTS idx_predictions_expires ON predictions (expires_at);

CREATE TABLE IF NOT EXISTS prediction_evaluations (
    eval_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    prediction_id   BIGINT NOT NULL UNIQUE REFERENCES predictions(prediction_id),
    evaluated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    actual_outcome  TEXT,
    actual_price    DOUBLE PRECISION,
    brier           DOUBLE PRECISION,
    log_loss        DOUBLE PRECISION,
    directional_hit BOOLEAN,
    abs_error       DOUBLE PRECISION,
    status          TEXT NOT NULL DEFAULT 'evaluated'
);

CREATE TABLE IF NOT EXISTS calibration_buckets (
    bucket_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_id     TEXT NOT NULL,
    horizon      TEXT NOT NULL,
    prob_bucket  TEXT NOT NULL,
    n            INT NOT NULL,
    mean_pred    DOUBLE PRECISION NOT NULL,
    mean_actual  DOUBLE PRECISION NOT NULL,
    period       JSONB NOT NULL DEFAULT '{}',
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    role       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'idle',
    meta       JSONB NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    agent_id    TEXT NOT NULL REFERENCES agents(agent_id),
    task        TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running','ok','error','timeout')),
    output_ref  TEXT,
    log         TEXT
);

CREATE TABLE IF NOT EXISTS research_hypotheses (
    research_id      TEXT PRIMARY KEY,
    question         TEXT NOT NULL,
    hypothesis       TEXT NOT NULL,
    data_sources     TEXT[] NOT NULL DEFAULT '{}',
    methodology      TEXT NOT NULL DEFAULT '',
    sample_period    JSONB NOT NULL DEFAULT '{}',
    experiment_design TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'proposed'
                     CHECK (status IN ('proposed','running','completed','revised','rejected')),
    created_by       TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    research_id   TEXT NOT NULL REFERENCES research_hypotheses(research_id),
    code_ref      TEXT NOT NULL DEFAULT '',
    params        JSONB NOT NULL DEFAULT '{}',
    results       JSONB NOT NULL DEFAULT '{}',
    limitations   TEXT NOT NULL DEFAULT '',
    conclusion    TEXT NOT NULL DEFAULT '',
    repro_info    JSONB NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'running',
    ran_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS strategies (
    strategy_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'experimental'
                CHECK (status IN ('experimental','paper','production','retired')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS strategy_versions (
    strategy_id    TEXT NOT NULL REFERENCES strategies(strategy_id),
    version        TEXT NOT NULL,
    entry_rules    JSONB NOT NULL DEFAULT '{}',
    exit_rules     JSONB NOT NULL DEFAULT '{}',
    position_sizing JSONB NOT NULL DEFAULT '{}',
    risk_limits    JSONB NOT NULL DEFAULT '{}',
    params         JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (strategy_id, version)
);

CREATE TABLE IF NOT EXISTS backtest_runs (
    run_id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    strategy_id     TEXT NOT NULL,
    version         TEXT NOT NULL,
    period          JSONB NOT NULL DEFAULT '{}',
    mode            TEXT NOT NULL CHECK (mode IN ('in_sample','out_of_sample','walk_forward')),
    costs_model     JSONB NOT NULL DEFAULT '{}',
    slippage_model  JSONB NOT NULL DEFAULT '{}',
    metrics         JSONB NOT NULL DEFAULT '{}',
    benchmark_metrics JSONB NOT NULL DEFAULT '{}',
    ran_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (strategy_id, version) REFERENCES strategy_versions(strategy_id, version)
);

CREATE TABLE IF NOT EXISTS portfolios (
    portfolio_id   TEXT PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('ai','quant','benchmark','paper','live')),
    base_currency  TEXT NOT NULL DEFAULT 'USD',
    inception      TIMESTAMPTZ NOT NULL DEFAULT now(),
    initial_cash   DOUBLE PRECISION NOT NULL DEFAULT 100000
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    portfolio_id TEXT NOT NULL REFERENCES portfolios(portfolio_id),
    ts           TIMESTAMPTZ NOT NULL,
    nav          DOUBLE PRECISION NOT NULL,
    cash         DOUBLE PRECISION NOT NULL,
    exposure     DOUBLE PRECISION NOT NULL DEFAULT 0,
    weights      JSONB NOT NULL DEFAULT '{}',
    drawdown     DOUBLE PRECISION,
    volatility   DOUBLE PRECISION,
    sharpe       DOUBLE PRECISION,
    PRIMARY KEY (portfolio_id, ts)
);

CREATE TABLE IF NOT EXISTS positions (
    portfolio_id TEXT NOT NULL REFERENCES portfolios(portfolio_id),
    asset_id     BIGINT NOT NULL REFERENCES assets(asset_id),
    qty          DOUBLE PRECISION NOT NULL,
    avg_cost     DOUBLE PRECISION NOT NULL,
    opened_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (portfolio_id, asset_id)
);

-- 交易：不可篡改，禁止事后补录改价
CREATE TABLE IF NOT EXISTS trades (
    trade_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    portfolio_id    TEXT NOT NULL REFERENCES portfolios(portfolio_id),
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    asset_id        BIGINT NOT NULL REFERENCES assets(asset_id),
    side            TEXT NOT NULL CHECK (side IN ('buy','sell')),
    qty             DOUBLE PRECISION NOT NULL CHECK (qty > 0),
    price           DOUBLE PRECISION NOT NULL CHECK (price > 0),
    fee             DOUBLE PRECISION NOT NULL DEFAULT 0,
    slippage        DOUBLE PRECISION NOT NULL DEFAULT 0,
    strategy_id     TEXT,
    strategy_version TEXT,
    rationale       TEXT NOT NULL DEFAULT '',
    risk_check_result JSONB NOT NULL DEFAULT '{}',
    realized_pnl    DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS live_trading_gate (
    id              INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled         BOOLEAN NOT NULL DEFAULT FALSE,
    authorized_by   TEXT,
    authorized_at   TIMESTAMPTZ,
    prerequisites   JSONB NOT NULL DEFAULT '{}'
);
INSERT INTO live_trading_gate (id, enabled) VALUES (1, FALSE) ON CONFLICT DO NOTHING;

-- 风控：仅授权用户经控制 API 可改；Agent 无写入路径
CREATE TABLE IF NOT EXISTS risk_limits (
    limit_key   TEXT PRIMARY KEY,
    value       DOUBLE PRECISION NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'global',
    updated_by  TEXT NOT NULL DEFAULT 'system',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS risk_events (
    event_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts           TIMESTAMPTZ NOT NULL DEFAULT now(),
    severity     TEXT NOT NULL CHECK (severity IN ('critical','high','medium','low')),
    rule         TEXT NOT NULL,
    detail       JSONB NOT NULL DEFAULT '{}',
    action_taken TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS kill_switch_state (
    id             INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    armed          BOOLEAN NOT NULL DEFAULT FALSE,
    triggered_at   TIMESTAMPTZ,
    trigger_reason TEXT,
    policy_snapshot JSONB NOT NULL DEFAULT '{}'
);
INSERT INTO kill_switch_state (id, armed) VALUES (1, FALSE) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS tasks (
    task_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','running','ok','error','skipped')),
    scheduled_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    attempts        INT NOT NULL DEFAULT 0,
    log_ref         TEXT
);

CREATE TABLE IF NOT EXISTS system_logs (
    log_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts         TIMESTAMPTZ NOT NULL DEFAULT now(),
    level      TEXT NOT NULL,
    component  TEXT NOT NULL,
    message    TEXT NOT NULL,
    detail     JSONB NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS notifications (
    notification_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    severity        TEXT NOT NULL CHECK (severity IN ('critical','high','medium','low')),
    channel         TEXT NOT NULL DEFAULT 'dashboard',
    payload         JSONB NOT NULL DEFAULT '{}',
    delivered_at    TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS archive_index (
    archive_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_type   TEXT NOT NULL,
    period      JSONB NOT NULL DEFAULT '{}',
    asset       TEXT,
    path        TEXT NOT NULL,
    location    TEXT NOT NULL CHECK (location IN ('hdd','ssd','github','ia')),
    checksum    TEXT NOT NULL DEFAULT '',
    size_bytes  BIGINT,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS storage_status (
    volume         TEXT PRIMARY KEY,
    connected      BOOLEAN NOT NULL,
    last_seen      TIMESTAMPTZ,
    degraded_since TIMESTAMPTZ
);

-- append-only 触发器：predictions / trades 原始记录禁止 UPDATE / DELETE
CREATE OR REPLACE FUNCTION argus_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'table % is append-only: % forbidden', TG_TABLE_NAME, TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_predictions_append_only ON predictions;
CREATE TRIGGER trg_predictions_append_only
    BEFORE UPDATE OR DELETE ON predictions
    FOR EACH ROW EXECUTE FUNCTION argus_append_only();

DROP TRIGGER IF EXISTS trg_trades_append_only ON trades;
CREATE TRIGGER trg_trades_append_only
    BEFORE UPDATE OR DELETE ON trades
    FOR EACH ROW EXECUTE FUNCTION argus_append_only();

-- 初始风控限额（规格书 §11；修改仅经授权控制 API）
INSERT INTO risk_limits (limit_key, value, scope) VALUES
    ('max_position_pct', 0.10, 'global'),
    ('max_daily_loss_pct', 0.02, 'global'),
    ('max_portfolio_drawdown_pct', 0.10, 'global'),
    ('max_asset_exposure_pct', 0.25, 'global'),
    ('max_trades_per_day', 20, 'global'),
    ('max_leverage', 1.0, 'global'),
    ('min_liquidity_usd', 10000, 'global')
ON CONFLICT DO NOTHING;

-- 初始数据源登记
INSERT INTO data_sources (source_id, name, kind, base_url) VALUES
    ('yfinance', 'Yahoo Finance (via yfinance)', 'equity', 'https://query1.finance.yahoo.com'),
    ('stooq', 'Stooq', 'equity', 'https://stooq.com'),
    ('binance', 'Binance Public REST', 'crypto', 'https://api.binance.com'),
    ('coingecko', 'CoinGecko Public API', 'crypto', 'https://api.coingecko.com'),
    ('polymarket_gamma', 'Polymarket Gamma API', 'polymarket', 'https://gamma-api.polymarket.com'),
    ('polymarket_clob', 'Polymarket CLOB API', 'polymarket', 'https://clob.polymarket.com'),
    ('fred', 'FRED (St. Louis Fed)', 'macro', 'https://api.stlouisfed.org'),
    ('rss', 'RSS News Feeds', 'news', '')
ON CONFLICT DO NOTHING;

-- 初始 Agent 登记
INSERT INTO agents (agent_id, name, role) VALUES
    ('chief_analyst', 'Chief Analyst', '统筹研究、综合报告、风险识别'),
    ('data_intelligence', 'Data Intelligence', '采集、清洗、完整性、数据源监控'),
    ('equity_research', 'Equity Research', '美股研究'),
    ('crypto_research', 'Crypto Research', '加密市场研究'),
    ('prediction_market', 'Prediction Market', 'Polymarket 研究'),
    ('macro_research', 'Macro Research', '宏观经济研究'),
    ('news_intelligence', 'News Intelligence', '新闻采集与分析'),
    ('quant_research', 'Quant Research', '统计与量化研究'),
    ('risk_manager', 'Risk Manager', '风险监督建议（执行由独立风控模块负责）'),
    ('model_evaluation', 'Model Evaluation', '模型与预测评估'),
    ('rd', 'R&D', '自主研究新方法')
ON CONFLICT DO NOTHING;