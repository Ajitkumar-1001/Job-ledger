"""Chain verify (FR-006) and state-versus-ledger consistency (FR-008), PRD §8.4."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from jobledger.ledger.append import COLUMNS, chain_enabled
from jobledger.ledger.canonical import ZERO_HASH, event_hash


def verify(conn: psycopg.Connection, work_order_id: UUID) -> dict[str, Any]:
    with conn.cursor(row_factory=dict_row) as cur:
        head = cur.execute(
            "SELECT last_seq, last_hash FROM ledger_heads WHERE work_order_id = %s", (work_order_id,)
        ).fetchone()
        rows = cur.execute(
            f"SELECT {', '.join(COLUMNS)} FROM decision_events WHERE work_order_id = %s ORDER BY seq",
            (work_order_id,),
        ).fetchall()
        now = cur.execute("SELECT now()").fetchone()
    assert head is not None and now is not None
    result: dict[str, Any] = {
        "work_order_id": str(work_order_id), "status": "VALID", "events_checked": 0,
        "head_seq": head["last_seq"], "head_hash": head["last_hash"],
        "first_broken_seq": None, "broken_reason": None, "verified_at": now["now"],
    }
    if not chain_enabled():
        result["status"] = "DISABLED"
        return result
    prev = ZERO_HASH
    for i, row in enumerate(rows, 1):
        reason = None
        if row["seq"] != i:
            reason = "SEQ_GAP"
        elif row["prev_hash"] != prev:
            reason = "PREV_HASH_MISMATCH"
        elif event_hash(prev, row) != row["hash"]:
            reason = "HASH_MISMATCH"
        if reason:
            result.update(status="BROKEN", first_broken_seq=row["seq"], broken_reason=reason)
            return result
        prev = row["hash"]
        result["events_checked"] = i
    if result["events_checked"] != head["last_seq"] or prev != head["last_hash"]:
        result.update(status="BROKEN", first_broken_seq=head["last_seq"], broken_reason="HEAD_MISMATCH")
    return result


def consistency(conn: psycopg.Connection, work_order_id: UUID) -> dict[str, Any]:
    mismatches: list[dict[str, Any]] = []
    with conn.cursor(row_factory=dict_row) as cur:
        for p in cur.execute(
            "SELECT p.id, p.status, e.payload->>'to_status' AS ledger_status FROM proposals p "
            "JOIN decision_events e ON e.id = p.last_event_id WHERE p.work_order_id = %s",
            (work_order_id,),
        ).fetchall():
            if p["status"] != p["ledger_status"]:
                mismatches.append({"entity": "proposal", "id": str(p["id"]), "field": "status",
                                   "state_value": p["status"], "ledger_value": p["ledger_status"]})
        for c in cur.execute(
            "SELECT c.id, c.approved_amount_cents, e.event_type, e.payload FROM commits c "
            "JOIN decision_events e ON e.id = c.ledger_event_id JOIN proposals p ON p.id = c.proposal_id "
            "WHERE p.work_order_id = %s",
            (work_order_id,),
        ).fetchall():
            ok = (c["event_type"] == "COMMIT" and c["payload"].get("commit_id") == str(c["id"])
                  and c["payload"].get("amount_cents") == c["approved_amount_cents"])
            if not ok:
                mismatches.append({"entity": "commit", "id": str(c["id"]), "field": "amount_cents",
                                   "state_value": c["approved_amount_cents"],
                                   "ledger_value": c["payload"].get("amount_cents")})
        wo = cur.execute(
            "SELECT nte_cents, effective_nte_cents FROM work_orders WHERE id = %s", (work_order_id,)
        ).fetchone()
        assert wo is not None
        latest = cur.execute(
            "SELECT payload FROM decision_events WHERE work_order_id = %s AND event_type = 'COMMIT' "
            "AND payload->>'proposal_type' = 'CHANGE_ORDER' ORDER BY seq DESC LIMIT 1",
            (work_order_id,),
        ).fetchone()
        if latest:
            expected = latest["payload"]["effect"]["effective_nte_cents_after"]
        else:
            # ponytail: out-of-gate change orders (G04, G05) have no COMMIT; their SEED_HISTORY
            # link carries the approved amount. §8.4 names only COMMIT effects; recorded in the report.
            oog = cur.execute(
                "SELECT payload FROM decision_events WHERE work_order_id = %s AND event_type = 'EVIDENCE_LINK' "
                "AND payload->>'link_kind' = 'SEED_HISTORY' ORDER BY seq DESC LIMIT 1",
                (work_order_id,),
            ).fetchone()
            expected = oog["payload"]["approved_amount_cents"] if oog else wo["nte_cents"]
        if wo["effective_nte_cents"] != expected:
            mismatches.append({"entity": "work_order", "id": str(work_order_id), "field": "effective_nte_cents",
                               "state_value": wo["effective_nte_cents"], "ledger_value": expected})
    return {"work_order_id": str(work_order_id),
            "status": "CONSISTENT" if not mismatches else "INCONSISTENT", "mismatches": mismatches}
