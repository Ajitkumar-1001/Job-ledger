"""Canonical JSON and hashing, PRD §8.4. The single canonicalizer (R-07)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

ZERO_HASH = "0" * 64


def _normalize(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        raise TypeError("floats are not allowed in canonical JSON")
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value).lower()
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    raise ValueError(f"unsupported type {type(value).__name__}")


def canonical(value: Any) -> str:
    return json.dumps(
        _normalize(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(value: Any) -> str:
    """input_hash / output_hash / document sha256: SHA-256(canonical(value))."""
    return sha256_hex(canonical(value))


def event_hash(prev_hash: str, row: dict[str, Any]) -> str:
    """hash = SHA-256(prev_hash + "\\n" + canonical(row)); row excludes prev_hash and hash."""
    body = {k: v for k, v in row.items() if k not in ("prev_hash", "hash")}
    return sha256_hex(prev_hash + "\n" + canonical(body))
