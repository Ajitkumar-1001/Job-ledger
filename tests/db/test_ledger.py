"""AC-002a immutability and AC-003a concurrent appends (PRD §16.1)."""

from __future__ import annotations

import threading
from uuid import UUID

import psycopg
import pytest

from jobledger.ledger.append import Event, append
from tests.conftest import connect


def test_immutability(seeded_workspace: UUID, app_conn: psycopg.Connection) -> None:
    row = app_conn.execute(
        "SELECT id, hash FROM decision_events ORDER BY created_at, seq LIMIT 1"
    ).fetchone()
    assert row is not None
    event_id, hash_before = row

    # jl_app: UPDATE and DELETE are refused by grants (42501)
    for stmt in ("UPDATE decision_events SET payload = '{}' WHERE id = %s",
                 "DELETE FROM decision_events WHERE id = %s"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as exc:
            app_conn.execute(stmt, (event_id,))
        assert exc.value.sqlstate == "42501"
        app_conn.rollback()

    # jl_owner: the trigger refuses UPDATE; the hash is unchanged
    with connect("owner") as owner:
        with pytest.raises(psycopg.errors.RaiseException, match="LEDGER_IMMUTABLE"):
            owner.execute("UPDATE decision_events SET payload = '{}' WHERE id = %s", (event_id,))
        owner.rollback()
        unchanged = owner.execute("SELECT hash FROM decision_events WHERE id = %s", (event_id,)).fetchone()
        assert unchanged == (hash_before,)

    # jl_maint: DELETE succeeds (retention); rolled back here to keep the seeded chain intact
    with connect("maint") as maint:
        maint.execute("DELETE FROM decision_events WHERE id = %s", (event_id,))
        assert maint.execute("SELECT count(*) FROM decision_events WHERE id = %s", (event_id,)).fetchone() == (0,)
        maint.rollback()


def test_concurrent_seq(seeded_workspace: UUID, app_conn: psycopg.Connection) -> None:
    # Given a work order with head seq 3: WO-E1 has a short seeded chain; pad it to 3
    wo = app_conn.execute("SELECT id FROM work_orders WHERE fixture_key = 'WO-E1'").fetchone()
    assert wo is not None
    wo_id: UUID = wo[0]
    head = app_conn.execute("SELECT last_seq FROM ledger_heads WHERE work_order_id = %s", (wo_id,)).fetchone()
    assert head is not None
    base = int(head[0])
    assert base <= 3
    while base < 3:
        append(app_conn, seeded_workspace, wo_id, _rule_eval())
        base += 1
    app_conn.commit()

    errors: list[Exception] = []

    def worker() -> None:
        try:
            with connect("app", seeded_workspace) as c:
                append(c, seeded_workspace, wo_id, _rule_eval())
                c.commit()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []

    seqs = [r[0] for r in app_conn.execute(
        "SELECT seq FROM decision_events WHERE work_order_id = %s ORDER BY seq", (wo_id,)
    ).fetchall()]
    assert seqs == list(range(1, 14))


def _rule_eval() -> Event:
    return Event(
        event_type="RULE_EVAL", actor_type="system", actor_id="system:test",
        payload={"rule_id": "SAFE-01", "context": "INTAKE", "output": {"result": "NO_MATCH"}},
        policy_version=1, rule_ids=["SAFE-01"],
    )
