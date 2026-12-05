"""Contract mock: serves the response examples of contract/openapi.json.

Run with ``uv run uvicorn jobledger.mock:app``. Every path and method in the
contract is registered. The first 2xx example is returned by default; a client
selects another response with ``Prefer: code=<status>; example=<name>``
(``example`` optional: the first example of that status is used). Path
parameters are accepted and ignored. Every response carries X-Request-Id.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract" / "openapi.json"
SPEC: dict[str, Any] = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

# (path template, METHOD) -> {status: {example_name: body}}; dict order = contract order.
ROUTES: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
for _path, _methods in SPEC["paths"].items():
    for _method, _op in _methods.items():
        _by_status: dict[int, dict[str, Any]] = {}
        for _status, _resp in _op["responses"].items():
            _media = _resp.get("content", {}).get("application/json", {})
            _by_status[int(_status)] = {
                name: ex["value"] for name, ex in _media.get("examples", {}).items()
            }
        ROUTES[(_path, _method.upper())] = _by_status

_PREFER_CODE = re.compile(r"code\s*=\s*(\d{3})")
_PREFER_EXAMPLE = re.compile(r"example\s*=\s*([A-Za-z0-9_-]+)")


def _error(status: int, code: str, message: str, details: dict[str, Any], request_id: str) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details, "request_id": request_id}}
    return JSONResponse(body, status_code=status, headers={"X-Request-Id": request_id})


async def serve(request: Request) -> Response:
    responses = ROUTES[(request.scope["route"].path, request.method)]
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    prefer = request.headers.get("prefer", "")
    code_match = _PREFER_CODE.search(prefer)
    example_match = _PREFER_EXAMPLE.search(prefer)
    available = [f"{s} {name}" for s, examples in responses.items() for name in examples]

    if code_match is None:
        status = min(s for s in responses if 200 <= s < 300)
    else:
        status = int(code_match.group(1))
        if status not in responses:
            return _error(400, "MOCK_UNKNOWN_CODE", f"No response {status} for this route.",
                          {"available": available}, request_id)
    examples = responses[status]
    name = example_match.group(1) if example_match else next(iter(examples))
    if name not in examples:
        return _error(400, "MOCK_UNKNOWN_EXAMPLE", f"No example {name!r} for status {status}.",
                      {"available": available}, request_id)
    return JSONResponse(examples[name], status_code=status, headers={"X-Request-Id": request_id})


app = FastAPI(title=SPEC["info"]["title"], version=SPEC["info"]["version"])
app.openapi_schema = SPEC
for _path, _method in ROUTES:
    app.add_api_route(_path, serve, methods=[_method], include_in_schema=False)
