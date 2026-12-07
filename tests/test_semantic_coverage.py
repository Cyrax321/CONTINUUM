"""Coverage pins for the pure semantic state helper (issue #2285)."""

from __future__ import annotations

from continuum.models import (
    Goal,
    Origin,
    PendingWork,
    PlanStep,
    Progress,
    Provenance,
    SemanticState,
)
from continuum.state.semantic import _weakest_from_state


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
