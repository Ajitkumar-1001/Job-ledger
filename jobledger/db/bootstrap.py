"""Create the four roles and the database as a superuser. Run once per cluster.

python -m jobledger.db.bootstrap   (reads BOOTSTRAP_DATABASE_URL; passwords from JL_*_PASSWORD
or, for local dev only, the role name)
"""

from __future__ import annotations

import os
import sys

import psycopg
from psycopg import sql

ROLES = ("jl_owner", "jl_app", "jl_seeder", "jl_maint")


def main() -> int:
    url = os.environ["BOOTSTRAP_DATABASE_URL"]
    dbname = os.environ.get("JL_DATABASE_NAME", "jobledger")
    with psycopg.connect(url, autocommit=True) as conn:
        for role in ROLES:
            pw = os.environ.get(f"JL_{role.upper()}_PASSWORD", role)
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            if not exists:
                bypass = sql.SQL(" BYPASSRLS") if role in ("jl_owner", "jl_maint") else sql.SQL("")
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}{}").format(
                        sql.Identifier(role), sql.Literal(pw), bypass
                    )
                )
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone():
            conn.execute(
                sql.SQL("CREATE DATABASE {} OWNER jl_owner").format(sql.Identifier(dbname))
            )
    print(f"bootstrap ok: roles {', '.join(ROLES)}; database {dbname}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
