"""AC-001a: a status change with no ledger event rolls back (PRD §16.1)."""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg
import pytest


def test_status_without_event_rolls_back(seeded_workspace: UUID, app_conn: psycopg.Connection) -> None:
    # Given a PENDING_APPROVAL proposal (WO-P1's DISPATCH proposal)
    row = app_conn.execute(
        "SELECT p.id, a.id FROM proposals p, actors a WHERE p.status = 'PENDING_APPROVAL' "
        "AND a.actor_key = 'ACT-SM' LIMIT 1"
    ).fetchone()
    assert row is not None
    proposal_id, actor_id = row
    missing_event = uuid4()

    # When jl_app calls jl_transition_proposal with p_status_event_id E and commits without inserting E
    app_conn.execute(
        "SELECT outcome FROM jl_transition_proposal(%s, %s, 'APPROVE', %s, NULL, NULL, false, %s)",
        (seeded_workspace, proposal_id, actor_id, missing_event),
    )
    with pytest.raises(psycopg.errors.RaiseException, match="BINDING_EVENT_MISSING"):
        app_conn.commit()
    app_conn.rollback()

    # Then status PENDING_APPROVAL; 0 commits
    status = app_conn.execute("SELECT status FROM proposals WHERE id = %s", (proposal_id,)).fetchone()
    assert status == ("PENDING_APPROVAL",)
    commits = app_conn.execute("SELECT count(*) FROM commits WHERE proposal_id = %s", (proposal_id,)).fetchone()
    assert commits == (0,)
