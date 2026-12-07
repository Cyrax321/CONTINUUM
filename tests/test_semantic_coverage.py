"""Coverage pins for the pure semantic state helper (issue #2285)."""

from __future__ import annotations

from continuum.events import Event, EventType
from continuum.models import (
    Goal,
    Origin,
    PendingWork,
    PlanStep,
    Progress,
    Provenance,
    SemanticState,
)
from continuum.state.semantic import _provenance, _weakest_from_state


def test_weakest_from_state_none() -> None:
    assert _weakest_from_state(None) is None


def test_weakest_from_state_folds_plan_and_pending_work() -> None:
    """Plan and pending_work provenances contribute candidates (#2285)."""
    state = SemanticState(
        run_id="run_w1",
        goal=Goal(description="g", provenance=Provenance(origin=Origin.DETERMINISTIC)),
        progress=Progress(provenance=Provenance(origin=Origin.DETERMINISTIC)),
        plan=[
            PlanStep(description="step", provenance=Provenance(origin=Origin.HUMAN)),
        ],
        pending_work=[
            PendingWork(description="task", provenance=Provenance(origin=Origin.LLM)),
        ],
    )
    # LLM (agent-asserted) is the weakest contributor.
    assert _weakest_from_state(state) is Origin.EXTERNAL_AGENT


def test_weakest_from_state_only_goal_and_progress() -> None:
    """With no plan or pending_work the goal/progress pair still derives."""
    state = SemanticState(
        run_id="run_w2",
        goal=Goal(description="g", provenance=Provenance(origin=Origin.DETERMINISTIC)),
        progress=Progress(provenance=Provenance(origin=Origin.DETERMINISTIC)),
    )
    assert _weakest_from_state(state) is Origin.DETERMINISTIC


def _event(*, payload: dict[str, object], source: Origin = Origin.HUMAN) -> Event:
    return Event(
        run_id="run_1",
        sequence=7,
        type=EventType.FINDING_ADDED,
        payload=payload,
        source=source,
    )


def test_a_valid_stamp_is_parsed_as_that_origin() -> None:
    provenance = _provenance(_event(payload={"derived_origin": "human"}))
    assert provenance.origin is Origin.HUMAN


def test_an_unknown_stamp_degrades_to_external_agent() -> None:
    provenance = _provenance(_event(payload={"derived_origin": "not-an-origin"}))
    assert provenance.origin is Origin.EXTERNAL_AGENT


def test_a_non_string_stamp_falls_back_to_the_event_source() -> None:
    for stamp in (42, {"origin": "human"}, ["human"]):
        provenance = _provenance(_event(payload={"derived_origin": stamp}))
        assert provenance.origin is Origin.HUMAN, (
            f"stamp {stamp!r} did not fall back to event.source"
        )


def test_a_missing_stamp_falls_back_to_the_event_source() -> None:
    provenance = _provenance(_event(payload={}))
    assert provenance.origin is Origin.HUMAN


def test_the_provenance_carries_the_event_identity_and_extractor() -> None:
    event = _event(payload={"derived_origin": "llm"})
    provenance = _provenance(event)
    assert provenance.source_sequence == event.sequence
    assert provenance.source_event_id == event.event_id
    assert provenance.extractor == "deterministic"
