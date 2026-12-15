"""FR-001: a status change commits in one transaction with the ledger event it references, or not at all."""

from collections.abc import Callable
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb


def approve(
    conn: psycopg.Connection,
    ids: dict[str, UUID],
    status_event_id: UUID,
    action: str | None = "APPROVE",
) -> UUID:
    """Approve the proposal as the connection's role, without committing. Returns the commit's id."""
    row = conn.execute(
        "SELECT outcome, commit_id "
        "FROM jl_transition_proposal(%s, %s, %s, %s, NULL, NULL, false, %s)",
        (ids["workspace_id"], ids["proposal_id"], action, uuid4(), status_event_id),
    ).fetchone()
    assert row is not None and row[0] == "COMMITTED"
    commit_id: UUID = row[1]
    return commit_id


def commit_payload(ids: dict[str, UUID], commit_id: UUID) -> dict[str, str]:
    """What a COMMIT event carries to bind an approval (§8.4): the commit, the proposal, its new status."""
    return {
        "commit_id": str(commit_id),
        "proposal_id": str(ids["proposal_id"]),
        "to_status": "COMMITTED",
    }


def append_event(
    conn: psycopg.Connection, ids: dict[str, UUID], event_id: UUID, payload: dict[str, str]
) -> None:
    conn.execute(
        "INSERT INTO decision_events (id, workspace_id, payload) VALUES (%s, %s, %s)",
        (event_id, ids["workspace_id"], Jsonb(payload)),
    )


def stored(conn: psycopg.Connection, ids: dict[str, UUID]) -> tuple[str, int]:
    """The proposal's committed status and its number of commits."""
    row = conn.execute(
        "SELECT status, (SELECT count(*) FROM commits WHERE proposal_id = p.id) "
        "FROM proposals p WHERE id = %s",
        (ids["proposal_id"],),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def test_status_without_event_rolls_back(
    app_conn: psycopg.Connection, pending_proposal: dict[str, UUID]
) -> None:
    """AC-001a (PRD §16.1): status without event cannot commit."""
    # Given a PENDING_APPROVAL proposal
    # When jl_app calls jl_transition_proposal with p_status_event_id E and commits without inserting E
    approve(app_conn, pending_proposal, uuid4())
    # Then COMMIT fails with BINDING_EVENT_MISSING
    with pytest.raises(psycopg.errors.RaiseException, match="BINDING_EVENT_MISSING"):
        app_conn.commit()
    # status PENDING_APPROVAL; 0 commits
    assert stored(app_conn, pending_proposal) == ("PENDING_APPROVAL", 0)


def test_status_with_event_commits(
    app_conn: psycopg.Connection, pending_proposal: dict[str, UUID]
) -> None:
    """The other half of FR-001: with its COMMIT event in the same transaction, the approval commits."""
    event_id = uuid4()
    commit_id = approve(app_conn, pending_proposal, event_id)
    append_event(app_conn, pending_proposal, event_id, commit_payload(pending_proposal, commit_id))
    app_conn.commit()
    assert stored(app_conn, pending_proposal) == ("COMMITTED", 1)


@pytest.mark.parametrize(
    ("spoil", "refused_by"),
    [
        (lambda payload: payload.update(to_status="REJECTED"), "proposals"),
        (lambda payload: payload.update(proposal_id="00000000-0000-0000-0000-000000000000"), "proposals"),
        (lambda payload: payload.pop("commit_id"), "commits"),
    ],
    ids=["another status", "another proposal", "no commit"],
)
def test_event_that_does_not_match_rolls_back(
    app_conn: psycopg.Connection,
    pending_proposal: dict[str, UUID],
    spoil: Callable[[dict[str, str]], object],
    refused_by: str,
) -> None:
    """§8.4: the event carries the status and the id of what it binds. Existing is not enough."""
    event_id = uuid4()
    commit_id = approve(app_conn, pending_proposal, event_id)
    payload = commit_payload(pending_proposal, commit_id)
    spoil(payload)
    append_event(app_conn, pending_proposal, event_id, payload)
    with pytest.raises(psycopg.errors.RaiseException, match="BINDING_EVENT_MISSING") as refusal:
        app_conn.commit()
    assert refusal.value.diag.table_name == refused_by
    assert stored(app_conn, pending_proposal) == ("PENDING_APPROVAL", 0)


def test_binding_judges_the_proposal_as_it_stands_at_commit(
    owner_conn: psycopg.Connection, pending_proposal: dict[str, UUID]
) -> None:
    """§8.4 compares at COMMIT. APPROVED never rests (§5.5), so passing through it needs no event."""
    event_id = uuid4()
    for status in ("APPROVED", "COMMITTED"):
        owner_conn.execute(
            "UPDATE proposals SET status = %s, last_event_id = %s WHERE id = %s",
            (status, event_id, pending_proposal["proposal_id"]),
        )
    payload = {"proposal_id": str(pending_proposal["proposal_id"]), "to_status": "COMMITTED"}
    append_event(owner_conn, pending_proposal, event_id, payload)
    owner_conn.commit()
    assert stored(owner_conn, pending_proposal) == ("COMMITTED", 0)


@pytest.mark.parametrize("action", ["REJECT", None])
def test_action_that_is_not_built_is_refused(
    app_conn: psycopg.Connection, pending_proposal: dict[str, UUID], action: str | None
) -> None:
    """Only APPROVE is built. Any other action must not fall through and approve."""
    with pytest.raises(psycopg.errors.FeatureNotSupported):
        approve(app_conn, pending_proposal, uuid4(), action)


def test_committed_proposal_is_not_approved_again(
    app_conn: psycopg.Connection, pending_proposal: dict[str, UUID]
) -> None:
    event_id = uuid4()
    commit_id = approve(app_conn, pending_proposal, event_id)
    append_event(app_conn, pending_proposal, event_id, commit_payload(pending_proposal, commit_id))
    app_conn.commit()
    with pytest.raises(psycopg.errors.RaiseException, match="PROPOSAL_NOT_PENDING"):
        approve(app_conn, pending_proposal, uuid4())


def test_proposal_of_another_workspace_is_not_approved(
    app_conn: psycopg.Connection, owner_conn: psycopg.Connection, pending_proposal: dict[str, UUID]
) -> None:
    other_workspace_id = uuid4()
    owner_conn.execute("INSERT INTO workspaces (id) VALUES (%s)", (other_workspace_id,))
    owner_conn.commit()
    with pytest.raises(psycopg.errors.RaiseException, match="PROPOSAL_NOT_PENDING"):
        approve(app_conn, pending_proposal | {"workspace_id": other_workspace_id}, uuid4())
