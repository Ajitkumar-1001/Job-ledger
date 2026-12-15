"""Shared fixtures. Each test session rebuilds the test database from the migrations."""

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from jobledger.db.migrate import migrate

# Local development defaults: PostgreSQL 18 in the jl-pg container, database jobledger_test.
OWNER_URL = os.environ.get(
    "MIGRATE_DATABASE_URL", "postgresql://jl_owner:jl_owner@localhost:55432/jobledger_test"
)
APP_URL = os.environ.get("DATABASE_URL", "postgresql://jl_app:jl_app@localhost:55432/jobledger_test")


@pytest.fixture(scope="session")
def database() -> None:
    """Drop the schema and apply every migration from zero, so a pass proves the migrations."""
    with psycopg.connect(APP_URL) as app:
        app_target = (app.info.host, app.info.port, app.info.dbname)
    with psycopg.connect(OWNER_URL, autocommit=True) as owner:
        name = owner.info.dbname
        if not name.endswith("_test"):
            pytest.exit(f"refusing to reset {name!r}: the database name must end with _test", 2)
        if app_target != (owner.info.host, owner.info.port, name):
            pytest.exit("DATABASE_URL and MIGRATE_DATABASE_URL must name the same test database", 2)
        owner.execute("DROP SCHEMA public CASCADE")
        owner.execute("CREATE SCHEMA public")
    migrate(OWNER_URL)
    assert migrate(OWNER_URL) == [], "a second run of the migrations must apply nothing"


@pytest.fixture
def app_conn(database: None) -> Iterator[psycopg.Connection]:
    """A connection as jl_app, the API's request role. Anything left uncommitted is rolled back."""
    with psycopg.connect(APP_URL) as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def owner_conn(database: None) -> Iterator[psycopg.Connection]:
    """A connection as jl_owner, for rows no function creates yet. Uncommitted work is rolled back."""
    with psycopg.connect(OWNER_URL) as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def pending_proposal(owner_conn: psycopg.Connection) -> dict[str, UUID]:
    """A PENDING_APPROVAL proposal, bound to its PROPOSAL event, in a new workspace."""
    ids = {"workspace_id": uuid4(), "proposal_id": uuid4()}
    event_id = uuid4()
    payload = {"proposal_id": str(ids["proposal_id"]), "to_status": "PENDING_APPROVAL"}
    owner_conn.execute("INSERT INTO workspaces (id) VALUES (%s)", (ids["workspace_id"],))
    owner_conn.execute(
        "INSERT INTO decision_events (id, workspace_id, payload) VALUES (%s, %s, %s)",
        (event_id, ids["workspace_id"], Jsonb(payload)),
    )
    owner_conn.execute(
        "INSERT INTO proposals (id, workspace_id, status, last_event_id) "
        "VALUES (%s, %s, 'PENDING_APPROVAL', %s)",
        (ids["proposal_id"], ids["workspace_id"], event_id),
    )
    owner_conn.commit()
    return ids
