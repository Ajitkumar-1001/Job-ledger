"""AC-064a: workspaces are UUID v4 and RLS hides other workspaces (PRD §16.4)."""

from __future__ import annotations

import logging
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from jobledger.app import app
from tests.conftest import connect, seed_new_workspace

SCOPED_TABLES = ("actors", "sites", "assets", "vendors", "compliance_documents", "rate_cards", "work_orders",
                 "documents", "proposals", "commits", "change_orders", "decision_events", "ledger_heads")


def test_cross_workspace_invisible(seeded_workspace: UUID, caplog: pytest.LogCaptureFixture) -> None:
    w1 = seeded_workspace
    w2 = seed_new_workspace()
    assert w1.version == 4 and w2.version == 4

    # W1's context selects W2's rows: 0 in every workspace-scoped table
    with connect("app", w1) as c1:
        w2_wo = c1.execute(
            "SELECT id FROM work_orders WHERE workspace_id = %s", (w2,)
        ).fetchone()
        assert w2_wo is None
        for table in SCOPED_TABLES:
            assert c1.execute(
                f"SELECT count(*) FROM {table} WHERE workspace_id = %s", (w2,)
            ).fetchone() == (0,), table
    with connect("app", w2) as c2:
        row = c2.execute("SELECT id FROM work_orders LIMIT 1").fetchone()
        assert row is not None
        w2_work_order: UUID = row[0]

    # GET W2's work order through W1's path: 404 NOT_FOUND; logs hold no full workspace id
    caplog.set_level(logging.INFO, logger="jobledger")
    resp = TestClient(app).get(f"/api/v1/workspaces/{w1}/work-orders/{w2_work_order}")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"
    lines = [r.getMessage() for r in caplog.records if r.name == "jobledger"]
    assert lines, "the request was not logged"
    assert all(str(w1) not in line and str(w2) not in line for line in lines)

    # and through its own path it is found
    ok = TestClient(app).get(f"/api/v1/workspaces/{w2}/work-orders/{w2_work_order}")
    assert ok.status_code == 200 and ok.json()["id"] == str(w2_work_order)


def test_unmatched_route_logs_no_workspace_id(seeded_workspace: UUID, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="jobledger")
    resp = TestClient(app).get(f"/api/v1/workspaces/{seeded_workspace}/no-such-route")
    assert resp.status_code == 404
    lines = [r.getMessage() for r in caplog.records if r.name == "jobledger"]
    assert lines and all(str(seeded_workspace) not in line for line in lines)
