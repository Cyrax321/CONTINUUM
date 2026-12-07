"""Coverage pins for the pure semantic state helper (issue #2285)."""

from __future__ import annotations

from typing import Any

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
from continuum.state.semantic import _provenance, _provenance_clamped, _weakest_from_state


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


def _provenance_clamped_event(derived_origin: Any, source: Origin) -> Event:
    return Event(
        run_id="run_prov",
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"derived_origin": derived_origin},
        source=source,
    )


def test_provenance_clamped_rejects_unknown_derived_origin_string() -> None:
    """An unparseable derived_origin string degrades to EXTERNAL_AGENT (#2284)."""
    event = _provenance_clamped_event("not-an-origin", Origin.LLM)
    provenance = _provenance_clamped(event, None)
    assert provenance.origin is Origin.EXTERNAL_AGENT
    assert provenance.source_sequence == event.sequence
    assert provenance.source_event_id == event.event_id
    assert provenance.extractor == "deterministic"


def test_provenance_clamped_valid_derived_origin_clamps_with_source() -> None:
    """A valid derived_origin string is clamped against the writer source."""
    event = _provenance_clamped_event("human", Origin.DETERMINISTIC)
    provenance = _provenance_clamped(event, None)
    # HUMAN (verified) vs DETERMINISTIC (observed): the weaker observed wins.
    assert provenance.origin is Origin.DETERMINISTIC

    event = _provenance_clamped_event("deterministic", Origin.HUMAN)
    provenance = _provenance_clamped(event, None)
    # DETERMINISTIC (observed) is weaker than HUMAN (verified).
    assert provenance.origin is Origin.DETERMINISTIC


def test_provenance_clamped_includes_weakest_seen_when_an_origin() -> None:
    """A weakest_seen Origin participates in the clamp; non-Origins are ignored."""
    event = _provenance_clamped_event("human", Origin.HUMAN)
    provenance = _provenance_clamped(event, Origin.LLM)
    # Without weakest_seen this would be HUMAN; LLM (agent-asserted) drags it down.
    assert provenance.origin is Origin.EXTERNAL_AGENT

    provenance = _provenance_clamped(event, "not-an-origin")
    assert provenance.origin is Origin.HUMAN


def test_provenance_clamped_non_string_claim_uses_event_source() -> None:
    """A non-string derived_origin falls back to the writer's own source."""
    for bad in (None, 42, {"origin": "human"}):
        event = _provenance_clamped_event(bad, Origin.LLM)
        provenance = _provenance_clamped(event, None)
        assert provenance.origin is Origin.LLM
