"""Pin the repair-step parser's arms in ``simulate.py`` (#2253).

``_parse_step`` turns one decoded JSON entry into a ``RepairStep`` through
five shapes: an already-built step passes through, a ``"kind:target"`` string
splits into kind and target, a mapping with ``kind``/``target`` carries the
full optional fields, and a mapping with an ``action`` string falls back to
the same split. Anything else is refused with a ``ValueError`` naming the
entry, and an unknown repair kind is refused by the enum itself.
"""

from __future__ import annotations

import pytest

from continuum.recovery.planner import RepairKind, RepairStep
from continuum.recovery.simulate import _parse_step


def test_a_repair_step_passes_through_unchanged() -> None:
    step = RepairStep(kind=RepairKind.HUMAN_REVIEW, target="goal")
    assert _parse_step(step) is step


def test_a_kind_target_string_splits_into_a_step() -> None:
    step = _parse_step("reconcile_action:act_1")
    assert step.kind is RepairKind.RECONCILE_ACTION
    assert step.target == "act_1"


def test_a_string_without_a_colon_is_refused() -> None:
    with pytest.raises(ValueError, match="expected '<repair_kind>:<target>'"):
        _parse_step("reconcile_action")


def test_a_string_with_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError):
        _parse_step("not_a_repair:act_1")


def test_a_kind_target_mapping_carries_the_optional_fields() -> None:
    step = _parse_step(
        {
            "kind": "renew_approval",
            "target": "plan_1",
            "reason": "expired",
            "blocking": False,
            "requires_human": True,
            "scope": "pandas",
        }
    )
    assert step.kind is RepairKind.RENEW_APPROVAL
    assert step.target == "plan_1"
    assert step.reason == "expired"
    assert step.blocking is False
    assert step.requires_human is True
    assert step.scope == "pandas"


def test_an_action_mapping_falls_back_to_the_kind_target_split() -> None:
    step = _parse_step(
        {"action": "revalidate_dependency:pandas", "reason": "moved", "requires_human": False}
    )
    assert step.kind is RepairKind.REVALIDATE_DEPENDENCY
    assert step.target == "pandas"
    assert step.reason == "moved"
    assert step.requires_human is False


def test_a_mapping_with_neither_kind_nor_a_kind_target_action_is_refused() -> None:
    with pytest.raises(ValueError, match="invalid repair step entry"):
        _parse_step({"action": "no colon here", "other": True})


def test_a_non_string_non_mapping_entry_is_refused() -> None:
    with pytest.raises(ValueError, match="invalid repair step entry"):
        _parse_step(42)
