"""Apply the numbered SQL migrations in order: python -m jobledger.db.migrate (PRD §10)."""

import os
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).parent / "migrations"


def migrate(url: str) -> list[int]:
    """Apply every migration not yet recorded in schema_migrations, each in its own transaction.

    Connects as jl_owner, which owns every object. Returns the versions applied.
    """
    applied: list[int] = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version int PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {version for (version,) in conn.execute("SELECT version FROM schema_migrations")}
        # ponytail: no lock. Two runs at once race, and the loser fails cleanly because each
        # migration is one transaction. Take pg_advisory_lock here when deploys can overlap.
        for path in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
            version = int(path.name[:3])
            if version in done:
                continue
            with conn.transaction():
                conn.execute(path.read_bytes())
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            applied.append(version)
    return applied


if __name__ == "__main__":
    print("applied:", migrate(os.environ["MIGRATE_DATABASE_URL"]))
