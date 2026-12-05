"""AC-005a: the PRD §8.4 test vector."""

from jobledger.ledger.canonical import canonical, event_hash

VECTOR = {
    "actor_id": "system:rules", "actor_role": None, "actor_type": "system",
    "authority_limit_at_time": None, "corrects_event_id": None,
    "created_at": "2026-11-10T12:00:00.000000Z", "event_type": "RULE_EVAL",
    "evidence_refs": [], "id": "00000000-0000-4000-8000-000000000001",
    "idempotency_key": None, "input_hash": None, "model_id": None, "output_hash": None,
    "payload": {"result": "NO_MATCH", "rule_id": "SAFE-01"}, "policy_version": 1,
    "prompt_version": None, "rule_ids": ["SAFE-01"], "seq": 1,
    "work_order_id": "00000000-0000-4000-8000-0000000000aa",
    "workspace_id": "00000000-0000-4000-8000-0000000000ff",
}


def test_vector() -> None:
    assert event_hash("0" * 64, VECTOR) == (
        "0f55f3a36d590a901d6807c9c24d7d496e89d4c7ad241ecccc0963c817ea4c9c"
    )


def test_rejects_float() -> None:
    import pytest

    with pytest.raises(TypeError):
        canonical({"a": 1.5})
