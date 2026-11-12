"""AC-061a: the seed command loads §8.7 in one transaction (PRD §16.4)."""

from __future__ import annotations

from uuid import UUID

import psycopg
import pytest

from jobledger.ledger.verify import consistency, verify

EXPECTED = {"sites": 3, "assets": 11, "vendors": 6, "compliance_documents": 13, "rate_cards": 6,
            "actors": 6, "work_orders": 14}


def test_seed(seeded_workspace: UUID, app_conn: psycopg.Connection) -> None:
    ws = app_conn.execute("SELECT status, policy_version FROM jl_workspace_get(%s)", (seeded_workspace,)).fetchone()
    assert ws == ("READY", 1)
    for table, n in EXPECTED.items():
        assert app_conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (n,), table
    for (wo_id,) in app_conn.execute("SELECT id FROM work_orders").fetchall():
        assert verify(app_conn, wo_id)["status"] == "VALID", wo_id
        assert consistency(app_conn, wo_id)["status"] == "CONSISTENT", wo_id


def test_failed_seed_leaves_no_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    """One transaction (FR-061, F-12): a failure mid-seed leaves no workspace row."""
    import jobledger.seed as seed_mod
    from tests.conftest import connect

    with connect("owner") as owner:
        before = owner.execute("SELECT count(*) FROM workspaces").fetchone()

    calls = {"n": 0}
    real = seed_mod._seed_work_order

    def boom(*args: object, **kwargs: object) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("injected seed failure")
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(seed_mod, "_seed_work_order", boom)
    with connect("seeder") as conn, pytest.raises(RuntimeError, match="injected"), conn.transaction():
        seed_mod.seed(conn)
    with connect("owner") as owner:
        assert owner.execute("SELECT count(*) FROM workspaces").fetchone() == before
        assert owner.execute("SELECT count(*) FROM workspaces WHERE status = 'SEEDING'").fetchone() == (0,)
