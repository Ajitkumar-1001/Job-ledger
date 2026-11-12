"""FastAPI app: workspace create and read, work order detail, identity, error envelope (PRD §9).

M1 scope (FR-064, FR-066). Act 1 and Act 2 routes arrive in C-02 and later.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from psycopg.rows import DictRow, dict_row

from jobledger.seed import seed

log = logging.getLogger("jobledger")
app = FastAPI(title="Job Ledger API", version="0.1.0")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", details: dict[str, Any] | None = None):
        self.status, self.code, self.message, self.details = status, code, message or code, details or {}


def workspace_ref(workspace_id: UUID | str) -> str:
    """Logs carry the first 12 hex chars of SHA-256(workspace id), never the id (PRD §15)."""
    return hashlib.sha256(str(workspace_id).encode()).hexdigest()[:12]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@contextmanager
def tx(workspace_id: UUID | None = None, url_env: str = "DATABASE_URL") -> Iterator[psycopg.Connection[DictRow]]:
    try:
        conn = psycopg.connect(os.environ[url_env], row_factory=dict_row)
    except psycopg.OperationalError as e:
        raise ApiError(503, "DATABASE_UNAVAILABLE") from e
    try:
        with conn, conn.transaction():
            if workspace_id is not None:
                conn.execute("SELECT set_config('app.workspace_id', %s, true)", (str(workspace_id),))
            yield conn
    finally:
        conn.close()


@app.middleware("http")
async def request_id_and_log(request: Request, call_next: Any) -> Any:
    rid = request.headers.get("X-Request-Id") or str(uuid4())
    request.state.request_id = rid
    response = await call_next(request)
    response.headers["X-Request-Id"] = rid
    ws = request.path_params.get("workspace_id")
    log.info(json.dumps({
        "request_id": rid, "method": request.method, "status": response.status_code,
        "route": str(request.scope.get("route").path) if request.scope.get("route") else request.url.path,  # type: ignore[union-attr]
        "workspace_ref": workspace_ref(ws) if ws else None,
    }))
    return response


@app.exception_handler(ApiError)
async def api_error(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"error": {
        "code": exc.code, "message": exc.message, "details": exc.details,
        "request_id": getattr(request.state, "request_id", None)}})


def _workspace_resource(conn: psycopg.Connection[DictRow], workspace_id: UUID) -> dict[str, Any]:
    ws = conn.execute("SELECT * FROM jl_workspace_get(%s)", (workspace_id,)).fetchone()
    if ws is None or ws["id"] is None:
        raise ApiError(404, "WORKSPACE_NOT_FOUND")
    actors = conn.execute(
        "SELECT id, actor_key, display_name, role FROM actors ORDER BY actor_key"
    ).fetchall()
    return {
        "id": str(ws["id"]), "created_at": _iso(ws["created_at"]),
        "expires_at": _iso(ws["created_at"] + timedelta(days=7)), "kind": ws["kind"],
        "policy_version": ws["policy_version"],
        "actors": [{"id": str(a["id"]), "actor_key": a["actor_key"], "display_name": a["display_name"],
                    "role": a["role"]} for a in actors],
        "budget_status": {"mode": "RECORDED", "spent_usd_micros": 0, "budget_usd_micros": 5000000},
        "features": {k: bool(os.environ.get(k, "false").lower() == "true") for k in (
            "FEATURE_CHANGE_ORDERS", "FEATURE_LLM_INTAKE", "FEATURE_RATE_03", "FEATURE_COMPLIANCE_OVERRIDE",
            "FEATURE_SITE_ACCESS_ACK", "FEATURE_POLICY_SIMULATION", "FEATURE_PDF_EXTRACTION")},
    }


@app.post("/api/v1/workspaces", status_code=201)
def create_workspace() -> dict[str, Any]:
    # ponytail: 429 per-IP limit and 503 MAX_LIVE_WORKSPACES (A-19) are not enforced yet; C-02.
    try:
        with psycopg.connect(os.environ["SEED_DATABASE_URL"]) as seed_conn, seed_conn.transaction():
            ws = seed(seed_conn)
    except psycopg.OperationalError as e:
        raise ApiError(503, "DATABASE_UNAVAILABLE") from e
    with tx(ws) as conn:
        return _workspace_resource(conn, ws)


@app.get("/api/v1/workspaces/{workspace_id}")
def get_workspace(workspace_id: UUID) -> dict[str, Any]:
    with tx(workspace_id) as conn:
        return _workspace_resource(conn, workspace_id)


def resolve_actor(conn: psycopg.Connection[DictRow], x_actor_id: str | None, *, write: bool) -> dict[str, Any] | None:
    """FR-066: the role comes from the actors table of the path's workspace, never the client."""
    if x_actor_id is None:
        if write:
            raise ApiError(401, "ACTOR_REQUIRED")
        return None
    try:
        actor_uuid = UUID(x_actor_id)
    except ValueError as e:
        raise ApiError(403, "ACTOR_NOT_FOUND") from e
    actor = conn.execute("SELECT id, actor_key, display_name, role FROM actors WHERE id = %s", (actor_uuid,)).fetchone()
    if actor is None:
        raise ApiError(403, "ACTOR_NOT_FOUND")
    return actor


@app.get("/api/v1/workspaces/{workspace_id}/work-orders/{work_order_id}")
def get_work_order(
    workspace_id: UUID, work_order_id: UUID, x_actor_id: str | None = Header(default=None)
) -> dict[str, Any]:
    with tx(workspace_id) as conn:
        _workspace_resource(conn, workspace_id)  # 404 WORKSPACE_NOT_FOUND first
        resolve_actor(conn, x_actor_id, write=False)
        wo = conn.execute(
            "SELECT w.*, s.name AS site_name, a.name AS asset_name, v.name AS vendor_name "
            "FROM work_orders w JOIN sites s ON s.id = w.site_id LEFT JOIN assets a ON a.id = w.asset_id "
            "LEFT JOIN vendors v ON v.id = w.vendor_id WHERE w.id = %s", (work_order_id,)
        ).fetchone()
        if wo is None:
            raise ApiError(404, "NOT_FOUND")
        docs = conn.execute(
            "SELECT id, kind, version, sha256, received_at FROM documents WHERE work_order_id = %s "
            "ORDER BY received_at, kind, version", (work_order_id,)).fetchall()
        proposals = conn.execute(
            "SELECT id, type, status, amount_cents, required_role, expires_at FROM proposals "
            "WHERE work_order_id = %s ORDER BY created_at", (work_order_id,)).fetchall()
        cos = conn.execute(
            "SELECT id, origin, approved_amount_cents, approved_by_actor_id, approver_role, approved_at "
            "FROM change_orders WHERE work_order_id = %s ORDER BY approved_at", (work_order_id,)).fetchall()
    return {
        "id": str(wo["id"]), "wo_number": wo["wo_number"], "site_name": wo["site_name"],
        "asset_name": wo["asset_name"], "trade": wo["trade"], "urgency": wo["urgency"], "status": wo["status"],
        "effective_nte_cents": wo["effective_nte_cents"],
        "pending_proposal_count": sum(1 for p in proposals if p["status"] == "PENDING_APPROVAL"),
        "latest_review_outcome": None, "description": wo["description"], "safety_match": wo["safety_match"],
        "safety_sources": wo["safety_sources"], "nte_cents": wo["nte_cents"],
        "vendor": {"id": str(wo["vendor_id"]), "name": wo["vendor_name"]} if wo["vendor_id"] else None,
        "scheduled_service_date": wo["scheduled_service_date"].isoformat() if wo["scheduled_service_date"] else None,
        "documents": [{"id": str(d["id"]), "kind": d["kind"], "version": d["version"], "sha256": d["sha256"],
                       "received_at": _iso(d["received_at"])} for d in docs],
        "proposals": [{"id": str(p["id"]), "type": p["type"], "status": p["status"], "amount_cents": p["amount_cents"],
                       "required_role": p["required_role"],
                       "expires_at": _iso(p["expires_at"]) if p["expires_at"] else None} for p in proposals],
        "change_orders": [{"id": str(c["id"]), "origin": c["origin"], "approved_amount_cents": c["approved_amount_cents"],
                           "approved_by": str(c["approved_by_actor_id"]), "approver_role": c["approver_role"],
                           "approved_at": _iso(c["approved_at"])} for c in cos],
        "reviews": [], "extraction": None,
    }


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
