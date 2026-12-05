"""Ledger append (PRD §8.2 decision_events, §8.4 hash chain). Component api.ledger."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from jobledger.ledger.canonical import ZERO_HASH, event_hash

COLUMNS = (
    "id", "workspace_id", "work_order_id", "seq", "event_type", "actor_type", "actor_id",
    "actor_role", "authority_limit_at_time", "payload", "evidence_refs", "policy_version",
    "rule_ids", "model_id", "prompt_version", "input_hash", "output_hash", "idempotency_key",
    "corrects_event_id", "prev_hash", "hash", "created_at",
)


def chain_enabled() -> bool:
    return os.environ.get("LEDGER_HASH_CHAIN_ENABLED", "true").lower() != "false"


@dataclass
class Event:
    event_type: str
    actor_type: str
    actor_id: str
    payload: dict[str, Any]
    policy_version: int
    id: UUID = field(default_factory=uuid4)
    actor_role: str | None = None
    authority_limit_at_time: int | None = None
    evidence_refs: list[dict[str, Any]] = field(default_factory=list)
    rule_ids: list[str] = field(default_factory=list)
    model_id: str | None = None
    prompt_version: str | None = None
    input_hash: str | None = None
    output_hash: str | None = None
    idempotency_key: str | None = None
    corrects_event_id: UUID | None = None


def append(
    conn: psycopg.Connection, workspace_id: UUID, work_order_id: UUID, event: Event
) -> dict[str, Any]:
    """Append one event inside the caller's transaction. Locks the chain head, assigns seq,
    computes the hash and inserts. Returns the stored row."""
    cur = conn.execute(
        "SELECT last_seq, last_hash, db_now FROM jl_lock_chain(%s, %s)", (workspace_id, work_order_id)
    )
    head = cur.fetchone()
    assert head is not None
    last_seq, last_hash, db_now = head
    row: dict[str, Any] = {
        "id": event.id, "workspace_id": workspace_id, "work_order_id": work_order_id,
        "seq": last_seq + 1, "event_type": event.event_type, "actor_type": event.actor_type,
        "actor_id": event.actor_id, "actor_role": event.actor_role,
        "authority_limit_at_time": event.authority_limit_at_time, "payload": event.payload,
        "evidence_refs": event.evidence_refs, "policy_version": event.policy_version,
        "rule_ids": event.rule_ids, "model_id": event.model_id,
        "prompt_version": event.prompt_version, "input_hash": event.input_hash,
        "output_hash": event.output_hash, "idempotency_key": event.idempotency_key,
        "corrects_event_id": event.corrects_event_id, "created_at": db_now,
    }
    if chain_enabled():
        prev = last_hash if last_seq > 0 else ZERO_HASH
        row["prev_hash"] = prev
        row["hash"] = event_hash(prev, row)
    else:
        row["prev_hash"] = None
        row["hash"] = None
    params = {k: Jsonb(v) if k in ("payload", "evidence_refs") else v for k, v in row.items()}
    conn.execute(
        f"INSERT INTO decision_events ({', '.join(COLUMNS)}) VALUES "
        f"({', '.join('%(' + c + ')s' for c in COLUMNS)})",
        params,
    )
    return row
