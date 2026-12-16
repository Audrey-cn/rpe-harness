"""D8-01: protocol limit, host-observed size, deprecation and constraint preservation."""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from rpe_harness import context as context_module
from rpe_harness.context import CapabilityContext, ContextStore, FactRequirement
from rpe_harness.mcsi import CausalState, MAX_SERIALIZED_BYTES, TaskType
from rpe_harness.review_context import prepare_context, recover_context

ROOT = Path(__file__).resolve().parents[1]


def _state(goal="x", **kwargs):
    options = {"source_ref": "event:fixed", "created_at": 100.0}
    options.update(kwargs)
    return CausalState(task_type=TaskType.DATA_PROCESSING, goal=goal, **options)


def test_protocol_limit_is_16kib_and_matches_spec_and_context_store():
    assert MAX_SERIALIZED_BYTES == 16 * 1024
    assert context_module._FACT_LIMIT == MAX_SERIALIZED_BYTES
    spec = (ROOT / "docs/mcsi-spec.md").read_text(encoding="utf-8")
    assert "16 KiB" in spec and "16384" in spec
    assert "< 500" not in spec
    assert "serialized_bytes()" in spec and "within_protocol_limit()" in spec


def test_state_size_boundary_is_exact_16kib_and_not_500_chars():
    base = _state()
    room = MAX_SERIALIZED_BYTES - base.serialized_bytes() + 1
    at_limit = _state(goal="g" * room)
    assert at_limit.serialized_bytes() == MAX_SERIALIZED_BYTES
    assert at_limit.within_protocol_limit()
    with pytest.warns(DeprecationWarning, match="is_minimal"):
        assert at_limit.is_minimal()  # The old 500-char heuristic would say False.
    with pytest.raises(ValueError, match="16 KiB"):
        _state(goal="g" * (room + 1))
    assert "context_tokens_saved" not in at_limit.to_dict()

    long_but_valid = _state(goal="x" * 600)
    assert long_but_valid.serialized_bytes() > 500
    assert long_but_valid.within_protocol_limit()


def test_legacy_self_reported_tokens_are_read_compatible_and_deprecated():
    event = {
        "task_type": "data.processing",
        "goal": "去重",
        "source_ref": "event:legacy",
        "created_at": 100.0,
        "context_tokens_saved": 999999,
    }
    with pytest.warns(DeprecationWarning, match="context_tokens_saved"):
        state = CausalState.from_event(event)
    assert state.context_tokens_saved == 999999
    # Host-observed size is independent of the self-reported integer.
    assert state.serialized_bytes() == len(
        json.dumps(state.to_dict(), ensure_ascii=False).encode("utf-8")
    )


def test_legacy_constructor_self_report_is_deprecated():
    with pytest.warns(DeprecationWarning, match="context_tokens_saved"):
        state = _state(context_tokens_saved=12)
    assert state.context_tokens_saved == 12
    assert "context_tokens_saved" in state.to_dict()


def test_legacy_invalid_self_report_is_still_rejected():
    with pytest.warns(DeprecationWarning):
        with pytest.raises(ValueError):
            CausalState.from_event({
                "task_type": "data.processing", "goal": "去重",
                "context_tokens_saved": -1,
            })
    # Legacy serialized states with the old default zero still load without noise.
    state = CausalState.from_event({
        "task_type": "data.processing", "goal": "去重", "context_tokens_saved": 0,
    })
    assert state.context_tokens_saved == 0


def _constraints_for(seed):
    rng = random.Random(seed)
    count = rng.randint(1, 8)
    return [f"constraint-{seed}-{n}-{rng.choice(['keep', 'no-drop', 'ordered'])}" for n in range(count)]


@pytest.mark.parametrize("seed", range(20))
def test_context_store_recover_preserves_declared_constraints_exactly(tmp_path, seed):
    constraints = _constraints_for(seed)
    store = ContextStore(tmp_path / f"context-{seed}.sqlite")
    ref = store.capture(
        source="explicit", event_id=f"event-{seed}", session_id="session-a",
        payload={"text": "constraints"}, facts={"input_path": "/workspace/in.csv",
                                                "constraints": constraints},
    )
    requirement = CapabilityContext("constraint.case", 1, (
        FactRequirement("input_path", "string"),
        FactRequirement("constraints", "string_list"),
    ))
    result = store.recover(
        requirement=requirement, session_id="session-a",
        facts={"input_path": "/workspace/in.csv", "output_path": "/workspace/out.csv"},
        source_refs=[ref],
    )
    assert result["status"] == "ready"
    assert result["facts"]["constraints"] == constraints
    assert result["recovered_fields"] == ["constraints"]
    assert result["provenance"]["constraints"] == [ref.to_dict()]

    conflict = store.recover(
        requirement=requirement, session_id="session-a",
        facts={"input_path": "/workspace/in.csv", "constraints": constraints[:-1] + ["different"]},
        source_refs=[ref],
    )
    assert conflict["status"] == "conflict"
    assert conflict["conflicts"] == ["constraints"]
    assert "constraints" not in conflict["facts"]


@pytest.mark.parametrize("seed", range(12))
def test_causal_state_roundtrip_preserves_constraints_without_truncation(seed):
    constraints = _constraints_for(seed)
    state = _state(goal="preserve constraints", constraints=constraints)
    again = CausalState.from_event(state.to_dict())
    assert again.constraints == constraints
    assert again.to_dict()["constraints"] == constraints


@pytest.mark.parametrize("seed", range(8))
def test_review_context_recovery_preserves_constraint_set_and_rejects_mismatch(tmp_path, seed):
    constraints = _constraints_for(seed)
    db = tmp_path / f"review-{seed}.sqlite"
    bundle = prepare_context(db, [{
        "source": "explicit", "event_id": f"decision-{seed}",
        "payload": {"text": "Explicit constraint decision."},
        "facts": {"constraints": constraints, "key_columns": ["id"]},
    }], "session-a")
    execution = {"input_path": "input.csv", "output_path": "out.csv", "key_columns": ["id"]}
    reordered = list(reversed(constraints))
    result = recover_context(db, bundle, "session-a", "tabular.deduplicate", execution, reordered)
    assert result["status"] == "ready"
    assert execution["key_columns"] == ["id"]
    with pytest.raises(ValueError, match="constraints"):
        recover_context(db, bundle, "session-a", "tabular.deduplicate", execution,
                        constraints[:-1] + ["added-constraint"])
