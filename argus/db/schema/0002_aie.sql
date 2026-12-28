-- ARGUS 2.0 Autonomous Intelligence Engine (AIE) Schema
-- 原则：全部幂等；派生数据（事件/观察/评分卡/简报）可 upsert；predictions/trades 的 append-only 约束不受影响。
-- 外部文本（新闻/网页）只作为数据存储，绝不作为指令执行。

CREATE TABLE IF NOT EXISTS aie_observations (
    observation_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    observed_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind           TEXT NOT NULL DEFAULT 'system_snapshot',
    data_freshness JSONB NOT NULL DEFAULT '{}',
    counts         JSONB NOT NULL DEFAULT '{}',
    anomalies      JSONB NOT NULL DEFAULT '[]',
    payload        JSONB NOT NULL DEFAULT '{}'
);

-- 统一事件库：不同来源发现的同一事件经 event_key 去重合并
CREATE TABLE IF NOT EXISTS detected_events (
    event_id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_key          TEXT NOT NULL UNIQUE,
    title              TEXT NOT NULL,
    category           TEXT NOT NULL DEFAULT 'uncategorized',
    kind               TEXT NOT NULL DEFAULT 'news_event'
                       CHECK (kind IN ('news_event','probability_shift','market_anomaly','novelty','source_discovery')),
    source             TEXT NOT NULL DEFAULT '',
    first_published_at TIMESTAMPTZ,
    detected_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    importance         DOUBLE PRECISION,
    confidence         DOUBLE PRECISION,
    status             TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','researching','closed')),
    related_assets     TEXT[] NOT NULL DEFAULT '{}',
    related_markets    TEXT[] NOT NULL DEFAULT '{}',
    potential_impact   TEXT NOT NULL DEFAULT '',
    actual_impact      TEXT NOT NULL DEFAULT '',
    payload            JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_detected_events_time ON detected_events (detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_detected_events_kind ON detected_events (kind, status);

CREATE TABLE IF NOT EXISTS research_plans (
    plan_id      TEXT PRIMARY KEY,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    question     TEXT NOT NULL,
    rationale    TEXT NOT NULL DEFAULT '',
    origin       TEXT NOT NULL DEFAULT '',          -- event / prediction_error / model_drift / discovery
    origin_ref   TEXT NOT NULL DEFAULT '',          -- event_key / model_id ...
    priority     DOUBLE PRECISION NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'proposed'
                 CHECK (status IN ('proposed','active','done','dropped')),
    payload      JSONB NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS reflections (
    reflection_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    period        DATE NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'daily' CHECK (kind IN ('daily','weekly','monthly')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    findings      JSONB NOT NULL DEFAULT '[]',
    data_quality  JSONB NOT NULL DEFAULT '{}',
    summary       TEXT NOT NULL DEFAULT '',
    narrative     TEXT
);
CREATE INDEX IF NOT EXISTS idx_reflections_period ON reflections (kind, period DESC);

CREATE TABLE IF NOT EXISTS agent_scorecards (
    scorecard_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    agent_id     TEXT NOT NULL,
    period       DATE NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    metrics      JSONB NOT NULL DEFAULT '{}',
    score        DOUBLE PRECISION,
    UNIQUE (agent_id, period)
);

-- 知识图谱边：未经验证的关系只能标记为 hypothesis
CREATE TABLE IF NOT EXISTS knowledge_graph_edges (
    edge_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    edge_key    TEXT NOT NULL UNIQUE,
    src_type    TEXT NOT NULL,
    src_id      TEXT NOT NULL,
    relation    TEXT NOT NULL
                CHECK (relation IN ('influences','correlates_with','predicts','responds_to',
                                    'belongs_to','reports_on','supports','contradicts')),
    dst_type    TEXT NOT NULL,
    dst_id      TEXT NOT NULL,
    confidence  DOUBLE PRECISION,
    evidence    JSONB NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'hypothesis' CHECK (status IN ('hypothesis','verified','rejected')),
    valid_from  TIMESTAMPTZ,
    valid_to    TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS improvement_actions (
    action_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action_key TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind       TEXT NOT NULL,
    proposal   TEXT NOT NULL,
    evidence   JSONB NOT NULL DEFAULT '{}',
    priority   DOUBLE PRECISION NOT NULL DEFAULT 0,
    status     TEXT NOT NULL DEFAULT 'proposed'
               CHECK (status IN ('proposed','approved','rejected','done'))
);

CREATE TABLE IF NOT EXISTS daily_briefs (
    brief_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brief_date DATE NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    brief      JSONB NOT NULL DEFAULT '{}',
    narrative  TEXT
);
