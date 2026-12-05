"""The contract mock returns every section 9 status and example (contract/openapi.json)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from jobledger.mock import CONTRACT_PATH, app

PATH_PARAM = re.compile(r"\{(\w+)\}")
FAKE_ID = "00000000-0000-4000-8000-0000000000ff"


def _tuples(spec: dict[str, Any]) -> list[tuple[str, str, int, str, Any]]:
    out: list[tuple[str, str, int, str, Any]] = []
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            for status, resp in op["responses"].items():
                examples = resp["content"]["application/json"]["examples"]
                assert examples, f"{method.upper()} {path} {status} has no example"
                for name, example in examples.items():
                    out.append((path, method.upper(), int(status), name, example["value"]))
    return out


def test_mock_returns_every_status_and_example() -> None:
    spec = json.loads(Path(CONTRACT_PATH).read_text(encoding="utf-8"))
    tuples = _tuples(spec)
    assert len(spec["paths"]) == 28
    assert len(tuples) > 200

    with TestClient(app) as client:
        for path, method, status, name, expected in tuples:
            url = PATH_PARAM.sub(FAKE_ID, path)
            headers = {"Prefer": f"code={status}; example={name}", "X-Request-Id": FAKE_ID}
            response = client.request(method, url, headers=headers)
            assert response.status_code == status, (method, path, status, name, response.text)
            assert response.json() == expected, (method, path, status, name)
            assert response.headers["x-request-id"] == FAKE_ID
            if status >= 400 and path != "/readyz":  # /readyz 503 is {"status":"not_ready",...} by PRD
                assert response.json()["error"]["code"] == name, (method, path, status, name)

        # No Prefer header: the first 2xx example; a generated X-Request-Id is present.
        response = client.get(f"/api/v1/workspaces/{FAKE_ID}")
        assert response.status_code == 200
        assert response.json()["id"] == FAKE_ID
        assert response.headers["x-request-id"]

        # Prefer with a code only: the first example of that status.
        response = client.post(f"/api/v1/workspaces/{FAKE_ID}/proposals/{FAKE_ID}/approve",
                               headers={"Prefer": "code=409"})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "PROPOSAL_BLOCKED"

        # Unknown code or example: 400 with the available codes listed.
        for prefer in ("code=418", "code=409; example=NOPE"):
            response = client.post(f"/api/v1/workspaces/{FAKE_ID}/proposals/{FAKE_ID}/approve",
                                   headers={"Prefer": prefer})
            assert response.status_code == 400
            body = response.json()["error"]
            assert body["code"].startswith("MOCK_UNKNOWN_")
            assert "409 PROPOSAL_EXPIRED" in body["details"]["available"]
