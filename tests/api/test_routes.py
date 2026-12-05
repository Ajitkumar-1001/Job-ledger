"""The real M1 routes return the §9.3 shapes the contract promises (required keys, recursively)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from jobledger.app import app

SPEC = json.loads((Path(__file__).resolve().parents[2] / "contract" / "openapi.json").read_text())
SCHEMAS = SPEC["components"]["schemas"]


def _resolve(schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in schema:
        return _resolve(SCHEMAS[schema["$ref"].rsplit("/", 1)[1]])
    for key in ("oneOf", "anyOf"):
        if key in schema:
            for s in schema[key]:
                if s.get("type") != "null":
                    return _resolve(s)
    return schema


def assert_shape(value: Any, schema: dict[str, Any], where: str) -> None:
    schema = _resolve(schema)
    if value is None:
        return
    if schema.get("type") == "object" and "required" in schema:
        assert isinstance(value, dict), where
        missing = set(schema["required"]) - set(value)
        assert not missing, f"{where} missing {sorted(missing)}"
        for k, sub in schema.get("properties", {}).items():
            if k in value:
                assert_shape(value[k], sub, f"{where}.{k}")
    elif schema.get("type") == "array" and "items" in schema:
        for i, item in enumerate(value):
            assert_shape(item, schema["items"], f"{where}[{i}]")


def test_workspace_and_work_order_shapes(seeded_workspace: UUID) -> None:
    client = TestClient(app)
    ws = client.get(f"/api/v1/workspaces/{seeded_workspace}")
    assert ws.status_code == 200
    assert_shape(ws.json(), SCHEMAS["Workspace"], "Workspace")
    actor = next(a for a in ws.json()["actors"] if a["actor_key"] == "ACT-SM")

    created = client.post("/api/v1/workspaces")
    assert created.status_code == 201
    assert_shape(created.json(), SCHEMAS["Workspace"], "Workspace(created)")

    # a work order with a pending proposal, read as ACT-SM: approve_state is enabled at $500.00
    with TestClient(app) as c:
        wo_id = _work_order_id(seeded_workspace, "WO-P1")
        r = c.get(f"/api/v1/workspaces/{seeded_workspace}/work-orders/{wo_id}", headers={"X-Actor-Id": actor["id"]})
    assert r.status_code == 200
    assert_shape(r.json(), SCHEMAS["WorkOrder"], "WorkOrder")
    pending = r.json()["proposals"][0]
    assert pending["status"] == "PENDING_APPROVAL"
    assert pending["approve_state"] == {"enabled": True, "disabled_reason": None, "max_amount_cents": 75000}
    assert r.json()["scheduled_service_date"] is not None

    # the same read without an actor is allowed; approve_state is disabled
    r2 = client.get(f"/api/v1/workspaces/{seeded_workspace}/work-orders/{wo_id}")
    assert r2.json()["proposals"][0]["approve_state"]["enabled"] is False

    # a closed golden case with a vendor and a committed proposal
    g02 = _work_order_id(seeded_workspace, "G02")
    r3 = client.get(f"/api/v1/workspaces/{seeded_workspace}/work-orders/{g02}", headers={"X-Actor-Id": actor["id"]})
    assert_shape(r3.json(), SCHEMAS["WorkOrder"], "WorkOrder(G02)")
    assert r3.json()["vendor"]["vendor_key"] == "V2"
    assert all(p["approve_state"]["disabled_reason"] == "Already committed" for p in r3.json()["proposals"])
    assert r3.json()["effective_nte_cents"] == 95000


def _work_order_id(ws: UUID, fixture_key: str) -> UUID:
    from tests.conftest import connect

    with connect("app", ws) as conn:
        row = conn.execute("SELECT id FROM work_orders WHERE fixture_key = %s", (fixture_key,)).fetchone()
        assert row is not None
        return UUID(str(row[0]))
