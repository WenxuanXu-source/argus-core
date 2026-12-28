"""SQL 迁移器：按编号顺序应用 argus/db/schema/*.sql，记录于 schema_migrations。"""

import hashlib
from pathlib import Path

import psycopg

from argus.config import settings

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"


def _dsn() -> str:
    return settings.argus_db_url.replace("postgresql+psycopg://", "postgresql://")


def migrate() -> list[str]:
    applied: list[str] = []
    with psycopg.connect(_dsn(), autocommit=False) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   name TEXT PRIMARY KEY,
                   checksum TEXT NOT NULL,
                   applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
               )"""
        )
        conn.commit()
        done = {r[0]: r[1] for r in conn.execute("SELECT name, checksum FROM schema_migrations")}
        for path in sorted(SCHEMA_DIR.glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode()).hexdigest()
            if path.name in done:
                if done[path.name] != checksum:
                    raise RuntimeError(f"migration {path.name} changed after apply")
                continue
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)",
                (path.name, checksum),
            )
            conn.commit()
            applied.append(path.name)
    return applied


if __name__ == "__main__":
    names = migrate()
    print("applied:", names or "none (up to date)")