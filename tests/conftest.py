"""Shared fixtures: one connection per database role, a fresh seeded workspace."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest

URLS = {
    "owner": os.environ.get("MIGRATE_DATABASE_URL", "postgresql://jl_owner:jl_owner@localhost:55432/jobledger"),
    "app": os.environ.get("DATABASE_URL", "postgresql://jl_app:jl_app@localhost:55432/jobledger"),
    "seeder": os.environ.get("SEED_DATABASE_URL", "postgresql://jl_seeder:jl_seeder@localhost:55432/jobledger"),
    "maint": os.environ.get("MAINT_DATABASE_URL", "postgresql://jl_maint:jl_maint@localhost:55432/jobledger"),
}
for _k, _v in (("DATABASE_URL", URLS["app"]), ("SEED_DATABASE_URL", URLS["seeder"])):
    os.environ.setdefault(_k, _v)


def connect(role: str, workspace_id: UUID | None = None) -> psycopg.Connection:
    conn = psycopg.connect(URLS[role])
    if workspace_id is not None:
        conn.execute("SELECT set_config('app.workspace_id', %s, false)", (str(workspace_id),))
        conn.commit()  # a session setting made inside an aborted transaction is rolled back too
    return conn


def seed_new_workspace() -> UUID:
    """Run the real seed command and return the new workspace id (last word of the last line)."""
    out = subprocess.run(
        [sys.executable, "-m", "jobledger.seed", "--workspace", "new"],
        capture_output=True, text=True, check=True,
    )
    return UUID(out.stdout.strip().splitlines()[-1].split()[-1])


@pytest.fixture(scope="session")
def seeded_workspace() -> UUID:
    return seed_new_workspace()


@pytest.fixture
def app_conn(seeded_workspace: UUID) -> Iterator[psycopg.Connection]:
    with connect("app", seeded_workspace) as conn:
        yield conn
