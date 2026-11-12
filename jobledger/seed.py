"""python -m jobledger.seed --workspace new  (FR-061). Loads fixtures/seed as jl_seeder in one
transaction, appends the seeded history to the ledger, then marks the workspace READY.

The seed is a plain script: fixture dicts in, SQL out. ponytail: G01–G12 close-out reviews
(§8.7 last sentence) need the M4 review engine and are not run here.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from jobledger.ledger.append import Event, append
from jobledger.ledger.canonical import content_hash
from jobledger.ledger.verify import consistency, verify

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "seed"
POLICY_VERSION = 1
TTL = timedelta(seconds=86400)


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def _ts(t0: datetime, spec: dict[str, Any]) -> datetime:
    d: date = t0.date() + timedelta(days=int(spec["day_offset"]))
    hh, mm = (int(x) for x in str(spec["time"]).split(":"))
    return datetime.combine(d, time(hh, mm), tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _resolve(t0: datetime, value: Any) -> Any:
    """Replace every {day_offset, time} object with its ISO timestamp, recursively."""
    if isinstance(value, dict):
        if set(value) == {"day_offset", "time"}:
            return _iso(_ts(t0, value))
        return {k: _resolve(t0, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(t0, v) for v in value]
    return value


def seed(conn: psycopg.Connection) -> UUID:
    ws_row = conn.execute("INSERT INTO workspaces DEFAULT VALUES RETURNING id, created_at").fetchone()
    assert ws_row is not None
    ws: UUID = ws_row[0]
    t0: datetime = ws_row[1]
    conn.execute("SELECT set_config('app.workspace_id', %s, true)", (str(ws),))

    actors: dict[str, dict[str, Any]] = {}
    for a in _load("actors.json"):
        aid = conn.execute(
            "INSERT INTO actors (workspace_id, actor_key, display_name, role) VALUES (%s, %s, %s, %s) RETURNING id",
            (ws, a["actor_key"], a["display_name"], a["role"]),
        ).fetchone()
        assert aid is not None
        actors[a["actor_key"]] = {"id": aid[0], "role": a["role"]}

    sites: dict[str, UUID] = {}
    for s in _load("sites.json"):
        sid = conn.execute(
            "INSERT INTO sites (workspace_id, site_key, name, lat_e6, lon_e6, site_phone_e164, access_note) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (ws, s["site_key"], s["name"], s["lat_e6"], s["lon_e6"], s["site_phone_e164"], s["access_note"]),
        ).fetchone()
        assert sid is not None
        sites[s["site_key"]] = sid[0]

    assets: dict[str, UUID] = {}
    for a in _load("assets.json"):
        aid = conn.execute(
            "INSERT INTO assets (workspace_id, site_id, asset_key, name, trade) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (ws, sites[a["site_key"]], a["asset_key"], a["name"], a["trade"]),
        ).fetchone()
        assert aid is not None
        assets[a["asset_key"]] = aid[0]

    vendors: dict[str, UUID] = {}
    for v in _load("vendors.json"):
        vid = conn.execute(
            "INSERT INTO vendors (workspace_id, vendor_key, name, trades, preferred, performance_score) "
            "VALUES (%s, %s, %s, %s::trade[], %s, %s) RETURNING id",
            (ws, v["vendor_key"], v["name"], v["trades"], v["preferred"], v["performance_score"]),
        ).fetchone()
        assert vid is not None
        vendors[v["vendor_key"]] = vid[0]

    for c in _load("compliance_documents.json"):
        expires_on = t0.date() + timedelta(days=int(c["expires_on_day_offset"]))
        row = {"vendor_key": c["vendor_key"], "kind": c["kind"], "trade": c["trade"],
               "document_number": c["document_number"], "expires_on": expires_on}
        conn.execute(
            "INSERT INTO compliance_documents (workspace_id, vendor_id, kind, trade, document_number, expires_on, row_sha256) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (ws, vendors[c["vendor_key"]], c["kind"], c["trade"], c["document_number"], expires_on, content_hash(row)),
        )
    for r in _load("rate_cards.json"):
        conn.execute(
            "INSERT INTO rate_cards (workspace_id, vendor_id, labor_rate_cents_per_hour, trip_charge_cents, "
            "materials_markup_cap_bp, row_sha256) VALUES (%s, %s, %s, %s, %s, %s)",
            (ws, vendors[r["vendor_key"]], r["labor_rate_cents_per_hour"], r["trip_charge_cents"],
             r["materials_markup_cap_bp"], content_hash(r)),
        )

    for path in sorted(FIXTURES.glob("work_orders/*.json")):
        _seed_work_order(conn, ws, t0, json.loads(path.read_text()), actors, sites, assets, vendors)

    conn.execute("UPDATE workspaces SET status = 'READY' WHERE id = %s", (ws,))
    return ws


def _seed_work_order(
    conn: psycopg.Connection, ws: UUID, t0: datetime, wo: dict[str, Any],
    actors: dict[str, dict[str, Any]], sites: dict[str, UUID], assets: dict[str, UUID], vendors: dict[str, UUID],
) -> None:
    fk = wo["fixture_key"]
    created = _ts(t0, wo["created_at"])
    status = wo["status"]
    safety = wo.get("safety")
    final_event_id = uuid4()  # the event bound to the work order's resting status
    created_event_id = uuid4()
    initial_status = "TRIAGE" if safety else "OPEN"
    last_event_id = created_event_id if status in ("OPEN", "TRIAGE") else final_event_id
    change_order = wo.get("change_order")
    effective_nte = change_order["amount_cents"] if change_order else wo["nte_cents"]

    wo_id = conn.execute(
        "INSERT INTO work_orders (workspace_id, created_at, wo_number, site_id, asset_id, trade, description, urgency, "
        "status, safety_match, safety_sources, nte_cents, effective_nte_cents, vendor_id, scheduled_service_date, "
        "fixture_key, last_event_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (ws, created, wo["wo_number"], sites[wo["site_key"]], assets[wo["asset_key"]], wo["trade"],
         wo["description"], wo["urgency"], status, bool(safety), ["SAFE-01"] if safety else [],
         wo["nte_cents"], effective_nte, vendors[wo["vendor_key"]] if wo["vendor_key"] else None,
         created.date() if wo.get("dispatch") or wo.get("pending_proposal") else None, fk, last_event_id),
    ).fetchone()
    assert wo_id is not None
    wid: UUID = wo_id[0]

    def ev(event_type: str, payload: dict[str, Any], occurred: datetime, *, actor: str = "system:seed",
           actor_type: str = "system", role: str | None = None, limit: int | None = None,
           rule_ids: list[str] | None = None, refs: list[dict[str, Any]] | None = None,
           event_id: UUID | None = None) -> UUID:
        e = Event(event_type=event_type, actor_type=actor_type, actor_id=actor, actor_role=role,
                  authority_limit_at_time=limit, payload={**payload, "occurred_at": _iso(occurred)},
                  policy_version=POLICY_VERSION, rule_ids=rule_ids or [], evidence_refs=refs or [],
                  id=event_id or uuid4())
        append(conn, ws, wid, e)
        return e.id

    def doc_ref(doc_id: UUID, sha: str) -> list[dict[str, Any]]:
        return [{"ref_type": "DOCUMENT", "id": str(doc_id), "field_path": "/body", "sha256": sha}]

    ev("EVIDENCE_LINK", {"link_kind": "WORK_ORDER_CREATED", "document_id": None, "source": "SEED",
                         "fixture_key": fk, "work_order_id": str(wid), "to_status": initial_status},
       created, event_id=created_event_id)
    ev("RULE_EVAL", {"rule_id": "SAFE-01", "context": "INTAKE", "subject_id": str(wid),
                     "inputs": {"text": wo["description"]},
                     "output": {"result": "MATCH" if safety else "NO_MATCH",
                                **({"flags": [safety]} if safety else {})}},
       created, actor="system:rules", rule_ids=["SAFE-01"])

    docs = sorted(wo["documents"], key=lambda d: (_ts(t0, d["received_at"]), d["kind"], d["version"]))
    doc_ids: dict[tuple[str, int], tuple[UUID, str]] = {}

    def insert_doc(d: dict[str, Any]) -> tuple[UUID, str]:
        body = _resolve(t0, d["body"])
        if "vendor_key" in body:
            body["vendor_id"] = str(vendors[body.pop("vendor_key")])
        sha = content_hash(body)
        did = conn.execute(
            "INSERT INTO documents (workspace_id, work_order_id, kind, version, fixture_key, body, sha256, received_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (ws, wid, d["kind"], d["version"], d["fixture_key"], Jsonb(body), sha, _ts(t0, d["received_at"])),
        ).fetchone()
        assert did is not None
        doc_ids[(d["kind"], d["version"])] = (did[0], sha)
        return did[0], sha

    def link(d: dict[str, Any], did: UUID, sha: str, to_status: str | None = None,
             event_id: UUID | None = None) -> UUID:
        payload: dict[str, Any] = {"link_kind": d["kind"], "document_id": str(did), "source": "SEED",
                                   "fixture_key": d["fixture_key"], "work_order_id": str(wid)}
        if to_status:
            payload["to_status"] = to_status
        return ev("EVIDENCE_LINK", payload, _ts(t0, d["received_at"]), refs=doc_ref(did, sha), event_id=event_id)

    def link_all(ds: list[dict[str, Any]]) -> None:
        for d in ds:
            is_invoice = d["kind"] == "INVOICE"
            did, sha = insert_doc(d)
            link(d, did, sha, to_status="CLOSED" if is_invoice else None,
                 event_id=final_event_id if is_invoice else None)

    dispatch = wo.get("dispatch")
    if dispatch:
        link_all([d for d in docs if d["kind"] == "ESTIMATE" and d["version"] == 1])
        _seed_dispatch(conn, ws, wid, t0, wo, dispatch, actors, vendors, ev)
        if change_order:
            link_all([d for d in docs if d["kind"] == "ESTIMATE" and d["version"] == 2])
            did, _ = doc_ids[("ESTIMATE", 2)]
            _seed_change_order(conn, ws, wid, t0, wo, change_order, did, actors, ev)
        link_all([d for d in docs if d["kind"] != "ESTIMATE"])
    elif wo.get("pending_proposal"):
        _seed_pending(conn, ws, wid, t0, wo, vendors, ev)


def _seed_dispatch(conn: psycopg.Connection, ws: UUID, wid: UUID, t0: datetime, wo: dict[str, Any],
                   dispatch: dict[str, Any], actors: dict[str, dict[str, Any]], vendors: dict[str, UUID], ev: Any) -> None:
    actor = actors[dispatch["actor_key"]]
    vendor_id = vendors[wo["vendor_key"]]
    amount = dispatch["amount_cents"]
    proposed_at = _ts(t0, dispatch["proposed_at"])
    approved_at = _ts(t0, dispatch["approved_at"])
    auth = conn.execute("SELECT result, limit_cents, required_role FROM jl_auth_01(%s, %s, %s)",
                        (actor["role"], amount, POLICY_VERSION)).fetchone()
    assert auth is not None and auth[0] == "ALLOW"
    proposal_event = uuid4()
    commit_event = uuid4()
    commit_id = uuid4()
    pid = conn.execute(
        "INSERT INTO proposals (workspace_id, created_at, work_order_id, type, status, amount_cents, vendor_id, required_role, "
        "selection, origin, expires_at, decided_at, last_event_id) VALUES (%s, %s, %s, 'DISPATCH', 'COMMITTED', %s, %s, %s, "
        "'SUGGESTED', 'SEED_GATE', %s, %s, %s) RETURNING id",
        (ws, proposed_at, wid, amount, vendor_id, auth[2], proposed_at + TTL, approved_at, commit_event),
    ).fetchone()
    assert pid is not None
    proposal_id: UUID = pid[0]
    ev("PROPOSAL", {"proposal_id": str(proposal_id), "proposal_type": "DISPATCH", "to_status": "PENDING_APPROVAL",
                    "amount_cents": amount, "vendor_id": str(vendor_id), "estimate_document_id": None,
                    "required_role": auth[2], "selection": "SUGGESTED", "expires_at": _iso(proposed_at + TTL),
                    "summary_text": f"Dispatch: {wo['vendor_key']} for {wo['wo_number']}.", "origin": "SEED_GATE"},
       proposed_at, event_id=proposal_event)
    for rule in ("COMP-01", "COMP-02"):
        ev("RULE_EVAL", {"rule_id": rule, "context": "CREATION", "subject_id": str(proposal_id),
                         "inputs": {"vendor_id": str(vendor_id)}, "output": {"result": "PASS"}},
           proposed_at, actor="system:rules", rule_ids=[rule])
    ev("RULE_EVAL", {"rule_id": "AUTH-01", "context": "APPROVAL_ATTEMPT", "subject_id": str(proposal_id),
                     "inputs": {"role": actor["role"], "amount_cents": amount},
                     "output": {"result": "ALLOW", "required_role": auth[2]},
                     "attempted_by_actor_id": str(actor["id"])},
       approved_at, actor="system:rules", rule_ids=["AUTH-01"])
    ev("HUMAN_DECISION", {"subject_kind": "PROPOSAL", "subject_id": str(proposal_id), "decision": "APPROVE",
                          "proposed_amount_cents": amount, "approved_amount_cents": amount, "reason": None,
                          "to_status": "APPROVED"},
       approved_at, actor=str(actor["id"]), actor_type="human", role=actor["role"], limit=auth[1])
    conn.execute(
        "INSERT INTO commits (id, workspace_id, created_at, proposal_id, approved_amount_cents, approver_actor_id, approver_role, "
        "policy_version, committed_at, ledger_event_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (commit_id, ws, approved_at, proposal_id, amount, actor["id"], actor["role"], POLICY_VERSION, approved_at, commit_event),
    )
    ev("COMMIT", {"commit_id": str(commit_id), "proposal_id": str(proposal_id), "proposal_type": "DISPATCH",
                  "amount_cents": amount, "effect": {"vendor_id": str(vendor_id), "work_order_status": "DISPATCHED"},
                  "to_status": "COMMITTED"},
       approved_at, event_id=commit_event)


def _seed_change_order(conn: psycopg.Connection, ws: UUID, wid: UUID, t0: datetime, wo: dict[str, Any],
                       co: dict[str, Any], estimate_doc_id: UUID, actors: dict[str, dict[str, Any]], ev: Any) -> None:
    actor = actors[co["actor_key"]]
    approved_at = _ts(t0, co["approved_at"])
    amount = co["amount_cents"]
    before = wo["nte_cents"]
    if co["origin"] == "SEED_GATE":
        proposed = co["proposed_cents"]
        req = conn.execute("SELECT required_role FROM jl_auth_01(%s, %s, %s)", ("cfo", proposed, POLICY_VERSION)).fetchone()
        auth = conn.execute("SELECT result, limit_cents FROM jl_auth_01(%s, %s, %s)",
                            (actor["role"], amount, POLICY_VERSION)).fetchone()
        assert req is not None and auth is not None and auth[0] == "ALLOW"
        commit_event = uuid4()
        commit_id = uuid4()
        proposed_at = approved_at - timedelta(minutes=20)
        pid = conn.execute(
            "INSERT INTO proposals (workspace_id, created_at, work_order_id, type, status, amount_cents, estimate_document_id, "
            "required_role, selection, origin, expires_at, decided_at, last_event_id) VALUES (%s, %s, %s, 'CHANGE_ORDER', "
            "'COMMITTED', %s, %s, %s, 'SUGGESTED', 'SEED_GATE', %s, %s, %s) RETURNING id",
            (ws, proposed_at, wid, proposed, estimate_doc_id, req[0], proposed_at + TTL, approved_at, commit_event),
        ).fetchone()
        assert pid is not None
        proposal_id: UUID = pid[0]
        ev("PROPOSAL", {"proposal_id": str(proposal_id), "proposal_type": "CHANGE_ORDER", "to_status": "PENDING_APPROVAL",
                        "amount_cents": proposed, "vendor_id": None, "estimate_document_id": str(estimate_doc_id),
                        "required_role": req[0], "selection": "SUGGESTED", "expires_at": _iso(proposed_at + TTL),
                        "summary_text": f"Change order: {wo['vendor_key']} for {wo['wo_number']}.", "origin": "SEED_GATE"},
           proposed_at)
        ev("RULE_EVAL", {"rule_id": "AUTH-01", "context": "APPROVAL_ATTEMPT", "subject_id": str(proposal_id),
                         "inputs": {"role": actor["role"], "amount_cents": amount},
                         "output": {"result": "ALLOW", "required_role": req[0]},
                         "attempted_by_actor_id": str(actor["id"])},
           approved_at, actor="system:rules", rule_ids=["AUTH-01"])
        ev("HUMAN_DECISION", {"subject_kind": "PROPOSAL", "subject_id": str(proposal_id), "decision": "APPROVE_WITH_EDIT",
                              "proposed_amount_cents": proposed, "approved_amount_cents": amount,
                              "reason": "Approved with contingency for refrigerant top-up on site.",
                              "to_status": "APPROVED"},
           approved_at, actor=str(actor["id"]), actor_type="human", role=actor["role"], limit=auth[1])
        conn.execute(
            "INSERT INTO commits (id, workspace_id, created_at, proposal_id, approved_amount_cents, approver_actor_id, "
            "approver_role, policy_version, committed_at, ledger_event_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (commit_id, ws, approved_at, proposal_id, amount, actor["id"], actor["role"], POLICY_VERSION, approved_at, commit_event),
        )
        co_id = conn.execute(
            "INSERT INTO change_orders (workspace_id, created_at, work_order_id, commit_id, origin, estimate_document_id, "
            "approved_amount_cents, approved_by_actor_id, approver_role, policy_version, approved_at) "
            "VALUES (%s, %s, %s, %s, 'SEED_GATE', %s, %s, %s, %s, %s, %s) RETURNING id",
            (ws, approved_at, wid, commit_id, estimate_doc_id, amount, actor["id"], actor["role"], POLICY_VERSION, approved_at),
        ).fetchone()
        assert co_id is not None
        ev("COMMIT", {"commit_id": str(commit_id), "proposal_id": str(proposal_id), "proposal_type": "CHANGE_ORDER",
                      "amount_cents": amount, "effect": {"change_order_id": str(co_id[0]),
                                                         "effective_nte_cents_before": before,
                                                         "effective_nte_cents_after": amount},
                      "to_status": "COMMITTED"},
           approved_at, event_id=commit_event)
    else:
        co_id = conn.execute(
            "INSERT INTO change_orders (workspace_id, created_at, work_order_id, commit_id, origin, estimate_document_id, "
            "approved_amount_cents, approved_by_actor_id, approver_role, policy_version, approved_at) "
            "VALUES (%s, %s, %s, NULL, 'FIXTURE_OUT_OF_GATE', %s, %s, %s, %s, %s, %s) RETURNING id",
            (ws, approved_at, wid, estimate_doc_id, amount, actor["id"], actor["role"], POLICY_VERSION, approved_at),
        ).fetchone()
        assert co_id is not None
        ev("EVIDENCE_LINK", {"link_kind": "SEED_HISTORY", "document_id": str(estimate_doc_id), "source": "SEED",
                             "fixture_key": wo["fixture_key"], "work_order_id": str(wid),
                             "change_order_id": str(co_id[0]), "origin": "FIXTURE_OUT_OF_GATE",
                             "approved_amount_cents": amount, "approved_by_actor_id": str(actor["id"]),
                             "effective_nte_cents_before": before},
           approved_at)


def _seed_pending(conn: psycopg.Connection, ws: UUID, wid: UUID, t0: datetime, wo: dict[str, Any],
                  vendors: dict[str, UUID], ev: Any) -> None:
    pp = wo["pending_proposal"]
    vendor_id = vendors[pp["vendor_key"]]
    proposal_event = uuid4()
    pid = conn.execute(
        "INSERT INTO proposals (workspace_id, created_at, work_order_id, type, status, amount_cents, vendor_id, required_role, "
        "selection, origin, expires_at, last_event_id) VALUES (%s, %s, %s, 'DISPATCH', 'PENDING_APPROVAL', %s, %s, %s, "
        "'SUGGESTED', 'SEED_GATE', %s, %s) RETURNING id",
        (ws, t0, wid, pp["amount_cents"], vendor_id, pp["required_role"], t0 + TTL, proposal_event),
    ).fetchone()
    assert pid is not None
    ev("PROPOSAL", {"proposal_id": str(pid[0]), "proposal_type": "DISPATCH", "to_status": "PENDING_APPROVAL",
                    "amount_cents": pp["amount_cents"], "vendor_id": str(vendor_id), "estimate_document_id": None,
                    "required_role": pp["required_role"], "selection": "SUGGESTED", "expires_at": _iso(t0 + TTL),
                    "summary_text": f"Dispatch: {pp['vendor_key']} for {wo['wo_number']}.", "origin": "SEED_GATE"},
       t0, event_id=proposal_event)
    for rule in ("COMP-01", "COMP-02"):
        ev("RULE_EVAL", {"rule_id": rule, "context": "CREATION", "subject_id": str(pid[0]),
                         "inputs": {"vendor_id": str(vendor_id)}, "output": {"result": "PASS"}},
           t0, actor="system:rules", rule_ids=[rule])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jobledger.seed")
    parser.add_argument("--workspace", choices=["new"], required=True)
    parser.parse_args(argv)
    url = os.environ["SEED_DATABASE_URL"]
    with psycopg.connect(url) as conn, conn.transaction():
        ws = seed(conn)
        for (wo_id,) in conn.execute("SELECT id FROM work_orders").fetchall():
            v, c = verify(conn, wo_id), consistency(conn, wo_id)
            if v["status"] != "VALID" or c["status"] != "CONSISTENT":
                raise RuntimeError(f"seed check failed for {wo_id}: {v} {c}")
    print(f"workspace READY {ws}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
