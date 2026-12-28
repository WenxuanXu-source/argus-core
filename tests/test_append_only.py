"""集成测试：predictions / trades 原始记录必须不可篡改。需要本机 argus 库。"""

import psycopg
import pytest

from argus.db.migrate import _dsn, migrate


@pytest.fixture(scope="module")
def conn():
    migrate()
    with psycopg.connect(_dsn()) as c:
        yield c
        c.rollback()


def _seed_prediction(conn) -> int:
    conn.execute(
        "INSERT INTO assets (symbol, asset_class, name) VALUES ('TEST-AO','equity','append-only test') "
        "ON CONFLICT (symbol, asset_class, exchange) DO NOTHING"
    )
    asset_id = conn.execute(
        "SELECT asset_id FROM assets WHERE symbol='TEST-AO'"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO models (model_id, name, family, task) VALUES ('test_ao','AO test','test','test') "
        "ON CONFLICT DO NOTHING"
    )
    conn.execute(
        "INSERT INTO model_versions (model_id, version) VALUES ('test_ao','v1') ON CONFLICT DO NOTHING"
    )
    row = conn.execute(
        """INSERT INTO predictions
           (asset_id, reference_price, direction, probability, horizon,
            model_id, model_version, data_timestamp, expires_at)
           VALUES (%s, 100, 'up', 0.6, '1d', 'test_ao', 'v1', now(), now() + interval '1 day')
           RETURNING prediction_id""",
        (asset_id,),
    ).fetchone()
    return row[0]


def test_prediction_update_forbidden(conn):
    pid = _seed_prediction(conn)
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("UPDATE predictions SET probability=0.9 WHERE prediction_id=%s", (pid,))
    conn.rollback()


def test_prediction_delete_forbidden(conn):
    pid = _seed_prediction(conn)
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("DELETE FROM predictions WHERE prediction_id=%s", (pid,))
    conn.rollback()


def test_trade_update_forbidden(conn):
    conn.execute(
        "INSERT INTO portfolios (portfolio_id, kind) VALUES ('test_ao_pf','paper') ON CONFLICT DO NOTHING"
    )
    conn.execute(
        "INSERT INTO assets (symbol, asset_class, name) VALUES ('TEST-AO','equity','append-only test') "
        "ON CONFLICT (symbol, asset_class, exchange) DO NOTHING"
    )
    asset_id = conn.execute("SELECT asset_id FROM assets WHERE symbol='TEST-AO'").fetchone()[0]
    tid = conn.execute(
        """INSERT INTO trades (portfolio_id, asset_id, side, qty, price)
           VALUES ('test_ao_pf', %s, 'buy', 1, 100) RETURNING trade_id""",
        (asset_id,),
    ).fetchone()[0]
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("UPDATE trades SET price=1 WHERE trade_id=%s", (tid,))
    conn.rollback()


def test_migrate_idempotent():
    assert migrate() == []