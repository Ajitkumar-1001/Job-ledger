"""The contract matches PRD §9.2: every endpoint row's path, method, success status and every
listed error code sits under the right operation. test_mock.py proves mock == contract; this
proves contract == PRD. The PRD is read as data."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRD = ROOT / "docs" / "prd" / "job-ledger-prd.md"
CONTRACT = ROOT / "contract" / "openapi.json"
ROW = re.compile(r"^\| (GET|POST) (\S+)(?: \(P2\))? \|")
CODE = re.compile(r"\b(\d{3}) ([A-Z][A-Z_]+(?: / [A-Z][A-Z_]+)?)")


def _rows() -> list[tuple[str, str, int, dict[int, set[str]]]]:
    text = PRD.read_text()
    start = text.index("### 9.2 Endpoints")
    end = text.index("### 9.3 Resources")
    rows = []
    for line in text[start:end].splitlines():
        m = ROW.match(line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        method, path = m.group(1), m.group(2)
        if "/healthz" in path:  # two endpoints on one row, with bare bodies
            continue
        success = int(re.match(r"(\d{3})", cells[3]).group(1))  # type: ignore[union-attr]
        errors: dict[int, set[str]] = {}
        for status, codes in CODE.findall(cells[4]):
            for code in codes.split(" / "):
                errors.setdefault(int(status), set()).add(code)
        rows.append((method.lower(), path.replace("{ws}", "/api/v1/workspaces/{workspace_id}"), success, errors))
    return rows


def test_contract_covers_every_prd_row() -> None:
    spec = json.loads(CONTRACT.read_text())
    rows = _rows()
    assert len(rows) >= 27
    for method, path, success, errors in rows:
        op = spec["paths"][path][method]
        assert str(success) in op["responses"], (method, path, success)
        for status, codes in errors.items():
            resp = op["responses"][str(status)]
            examples = resp["content"]["application/json"]["examples"]
            for code in codes:
                assert code in examples, (method, path, status, code)
                assert examples[code]["value"]["error"]["code"] == code
        if "/workspaces/{workspace_id}" in path:
            for status, code in ((404, "WORKSPACE_NOT_FOUND"), (404, "NOT_FOUND"), (422, "VALIDATION_FAILED"),
                                 (503, "DATABASE_UNAVAILABLE"), (503, "LEDGER_APPEND_FAILED"), (500, "INTERNAL_ERROR")):
                assert code in op["responses"][str(status)]["content"]["application/json"]["examples"], (path, code)
