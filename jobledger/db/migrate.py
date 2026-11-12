"""Apply numbered SQL migrations once, in order, as jl_owner.

python -m jobledger.db.migrate   (reads MIGRATE_DATABASE_URL)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def applied_version(conn: psycopg.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version int PRIMARY KEY, name text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    row = conn.execute("SELECT coalesce(max(version), 0) FROM schema_migrations").fetchone()
    return int(row[0]) if row else 0


def migrate(url: str) -> list[str]:
    applied: list[str] = []
    with psycopg.connect(url) as conn:
        current = applied_version(conn)
        conn.commit()
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = int(path.name.split("_", 1)[0])
            if version <= current:
                continue
            with conn.transaction():
                conn.execute(path.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                    (version, path.name),
                )
            applied.append(path.name)
    return applied


def main() -> int:
    applied = migrate(os.environ["MIGRATE_DATABASE_URL"])
    print("applied: " + (", ".join(applied) or "nothing"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
