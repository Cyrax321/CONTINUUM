from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from continuum.actions import ActionLedger, ProbeReconciler, Resolution, reconcile_pending
from continuum.actions.authority import record_authority_consumed
from continuum.budgets import BudgetConfigError, load_budgets
from continuum.checkpoint import CheckpointManager
from continuum.environment import CallableProvider, StaticProvider, capture
from continuum.events import EventType
from continuum.models import (
    Component,
    Origin,
    RecoveryMode,
    RecoverySafety,
    Run,
    StateStatus,
    utcnow,
)
from continuum.recovery import (
    SEVERITY,
    MemoryLedgerBackend,
    RecoveryDecision,
    RecoveryEngine,
    RecoveryLedger,
    RepairKind,
    render_contract,
    verify_contract,
)
from continuum.recovery.guidance import human_steps_for
from continuum.storage import SQLiteStorage


@pytest.fixture
def store() -> Iterator[SQLiteStorage]:
    storage = SQLiteStorage(":memory:")
    storage.create_run(Run(run_id="run_1", goal="Analyze 100 documents"))
    storage.append_event(
        "run_1", EventType.RUN_STARTED, {"goal": "Analyze 100 documents", "total": 100}
    )
    yield storage
    storage.close()


def env(dataset: str = "v3"):  # type: ignore[no-untyped-def]
    return capture("run_1", StaticProvider(dataset=dataset))


def seed(store: SQLiteStorage, *, docs: int = 20, dataset: str = "v3") -> None:
    store.append_event(
        "run_1", EventType.DEPENDENCY_DECLARED, {"resource": "dataset", "version": dataset}
    )
    store.append_event(
        "run_1",
        EventType.EVIDENCE_ADDED,
        {"evidence_id": "paper_1", "summary": "study", "source": "dataset"},
    )
    store.append_event(
        "run_1",
        EventType.FINDING_ADDED,
        {"finding_id": "finding_1", "claim": "X", "evidence": ["paper_1"]},
    )
    for i in range(docs):
        store.append_event("run_1", EventType.WORK_COMPLETED, {"doc": i})
    CheckpointManager(store).checkpoint("run_1", environment=env(dataset))


# --- the clean path -------------------------------------------------------- #


def test_an_intact_run_resumes(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))

    assert decision.mode is RecoveryMode.RESUME
    assert decision.safe
    assert not decision.plan
    assert decision.contract.recovery_status is RecoverySafety.SAFE_TO_RESUME
    assert decision.contract.next_allowed_action is None
    assert decision.state.progress.completed == 20


def test_resume_permits_any_action(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    assert decision.permits("anything_at_all")


# --- environment drift ----------------------------------------------------- #


def test_a_changed_dependency_requires_repair(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.mode is RecoveryMode.REPAIR_AND_RESUME
    assert decision.contract.recovery_status is RecoverySafety.REQUIRES_REPAIR
    assert decision.plan.of_kind(RepairKind.REVALIDATE_DEPENDENCY)
    assert "dataset" in str(decision.contract.invalidated)


def test_repairs_are_ordered_prerequisites_first(store: SQLiteStorage) -> None:
    """Re-pin the dependency before re-deriving what rests on it."""
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    kinds = [s.kind for s in decision.plan.steps]

    assert kinds.index(RepairKind.REVALIDATE_DEPENDENCY) < kinds.index(RepairKind.REDERIVE_EVIDENCE)
    assert kinds.index(RepairKind.REDERIVE_EVIDENCE) < kinds.index(RepairKind.REDERIVE_FINDING)


def test_progress_survives_environment_drift(store: SQLiteStorage) -> None:
    """Repair must not discard verified work."""
    seed(store, docs=60)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    assert decision.state.progress.completed == 60


# --- uncertain side effects dominate --------------------------------------- #


def test_an_uncertain_side_effect_requests_a_human(store: SQLiteStorage) -> None:
    seed(store)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.contract.recovery_status is RecoverySafety.REQUIRES_HUMAN
    assert decision.uncertain_actions


def test_caution_dominates_when_signals_disagree(store: SQLiteStorage) -> None:
    """A stale dataset says REPAIR; an unknown side effect says REQUEST_HUMAN.

    The more cautious answer must win regardless of evaluation order.
    """
    seed(store)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert SEVERITY[decision.mode] > SEVERITY[RecoveryMode.REPAIR_AND_RESUME]


def test_reconciling_the_effect_downgrades_the_decision(store: SQLiteStorage) -> None:
    """Once the world is known, the run drops back to ordinary repair."""
    seed(store)
    ledger = ActionLedger(store, "run_1")
    ledger.claim("github.create_issue", {"title": "Bug"})

    engine = RecoveryEngine(store)
    assert engine.assess("run_1", current_environment=env("v4")).mode is RecoveryMode.REQUEST_HUMAN

    reconcile_pending(
        ledger, ProbeReconciler(lambda a: Resolution(occurred=True, external_id="481"))
    )
    after = engine.assess("run_1", current_environment=env("v4"))
    assert after.mode is RecoveryMode.REPAIR_AND_RESUME
    assert not after.uncertain_actions


def test_reconciliation_is_the_first_repair_step(store: SQLiteStorage) -> None:
    """Nothing else is safe while the world may have been modified."""
    seed(store)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    first = decision.plan.first
    assert first is not None
    assert first.kind is RepairKind.RECONCILE_ACTION


def test_an_escalated_action_still_requests_a_human(store: SQLiteStorage) -> None:
    seed(store)
    ledger = ActionLedger(store, "run_1")
    outcome = ledger.claim("payment.charge", {"amount": 100})
    ledger.flag_for_review(outcome.key, "provider unreachable")

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.plan.requires_human


# --- other escalations ----------------------------------------------------- #


def test_an_expired_approval_needs_a_person(store: SQLiteStorage) -> None:
    store.append_event(
        "run_1", EventType.APPROVAL_REQUESTED, {"approval_id": "ap_1", "subject": "publish"}
    )
    store.append_event(
        "run_1",
        EventType.APPROVAL_GRANTED,
        {
            "approval_id": "ap_1",
            "expires_at": (utcnow() - timedelta(hours=1)).isoformat(),
        },
    )
    CheckpointManager(store).checkpoint("run_1", environment=env())

    decision = RecoveryEngine(store).assess("run_1", current_environment=env())
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.plan.of_kind(RepairKind.RENEW_APPROVAL)


def test_an_unverifiable_resource_needs_a_person(store: SQLiteStorage) -> None:
    """UNKNOWN is not repairable by machine: nobody knows what is true."""
    seed(store)

    def down() -> str:
        raise ConnectionError("dataset service unreachable")

    decision = RecoveryEngine(store).assess(
        "run_1", current_environment=capture("run_1", CallableProvider({"dataset": down}))
    )
    assert decision.mode is RecoveryMode.REQUEST_HUMAN


def test_a_model_switch_requires_revalidation(store: SQLiteStorage) -> None:
    store.append_event("run_1", EventType.MODEL_CHANGED, {"model": "model-a"})
    store.append_event(
        "run_1",
        EventType.MODEL_ASSUMPTION_RECORDED,
        {"item_id": "a1", "description": "assumes JSON tool syntax"},
    )
    CheckpointManager(store).checkpoint("run_1", environment=env())

    decision = RecoveryEngine(store).assess(
        "run_1", current_environment=env(), expected_model="model-b"
    )
    assert decision.mode is RecoveryMode.REPAIR_AND_RESUME
    assert decision.plan.of_kind(RepairKind.REVALIDATE_MODEL_STATE)


def test_a_run_with_no_history_aborts(store: SQLiteStorage) -> None:
    store.create_run(Run(run_id="run_empty", goal="g"))
    from continuum.checkpoint import CheckpointError

    with pytest.raises(CheckpointError):
        RecoveryEngine(store).assess("run_empty")


def test_an_invalid_goal_forces_a_replan(store: SQLiteStorage) -> None:
    """Work cannot be repaired toward a goal that no longer holds."""
    from continuum.models import Component, ComponentValidationEntry, StateStatus
    from continuum.state.validator import StateValidator

    class GoalDoubting(StateValidator):
        def validate(self, state, **kw):  # type: ignore[no-untyped-def]
            outcome = super().validate(state, **kw)
            statuses = [e for e in outcome.report.statuses if e.component is not Component.GOAL] + [
                ComponentValidationEntry(
                    component=Component.GOAL,
                    status=StateStatus.CONFLICTED,
                    detail="the requester withdrew the objective",
                )
            ]
            report = outcome.report.model_copy(
                update={"statuses": statuses, "safe_to_resume": False}
            )
            return type(outcome)(
                state=outcome.state,
                report=report,
                environment_diff=outcome.environment_diff,
            )

    seed(store)
    decision = RecoveryEngine(store, validator=GoalDoubting()).assess(
        "run_1", current_environment=env("v3")
    )
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert SEVERITY[decision.mode] > SEVERITY[RecoveryMode.REPLAN]
    assert any("goal" in r for r in decision.rationale) or decision.plan.requires_human


def test_a_run_with_events_but_no_checkpoint_still_recovers(
    store: SQLiteStorage,
) -> None:
    """No checkpoint is not the same as no history."""
    for i in range(5):
        store.append_event("run_1", EventType.WORK_COMPLETED, {"doc": i})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env())
    assert decision.mode is not RecoveryMode.ABORT
    assert decision.state.progress.completed == 5
    assert decision.restored.checkpoint is None


def test_the_environment_diff_is_exposed_on_the_decision(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    assert decision.environment_diff.changed
    assert decision.environment_diff.for_resource("dataset") is not None


def test_no_environment_supplied_blocks_a_clean_resume(store: SQLiteStorage) -> None:
    """Never validated is not the same as validated clean."""
    seed(store)
    decision = RecoveryEngine(store).assess("run_1")
    assert decision.mode is not RecoveryMode.RESUME


# --- the contract gates behaviour ------------------------------------------ #


def test_the_contract_names_exactly_one_next_action(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.contract.next_allowed_action is not None
    assert len(decision.contract.required_actions) > 1  # more work exists
    assert decision.contract.next_allowed_action == decision.contract.required_actions[0]


def test_the_contract_refuses_out_of_order_work(store: SQLiteStorage) -> None:
    seed(store)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert not decision.permits("rederive_finding:finding_1")
    assert decision.permits(decision.contract.next_allowed_action or "")


def test_an_aborted_contract_advertises_no_next_action(store: SQLiteStorage) -> None:
    """Issue #1058: a run the engine declared unsafe must not simultaneously
    name a permitted action, even though a repair plan still exists."""
    seed(store)
    store.append_event(
        "run_1",
        EventType.RISK_OBSERVED,
        {"trigger": "side_effect_duplicate", "score": 1.0},
        source=Origin.EXTERNAL_MONITOR,
    )
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.mode is RecoveryMode.ABORT
    assert decision.contract.recovery_status is RecoverySafety.UNSAFE
    # The plan is real -- the drift did produce repair steps -- but under
    # ABORT none of them is permitted.
    assert decision.plan.first is not None
    assert decision.contract.next_allowed_action is None
    assert decision.permits("revalidate_dependency:dataset") is False
    # An auditor still sees the work that exists; only the permission is gone.
    assert decision.contract.required_actions


def test_a_rollback_contract_advertises_no_next_action(store: SQLiteStorage) -> None:
    """The same rule as ABORT holds for risk-driven ROLLBACK (issue #1058)."""
    seed(store)
    store.append_event(
        "run_1",
        EventType.RISK_OBSERVED,
        {"trigger": "meltdown", "score": 1.0},
        source=Origin.EXTERNAL_MONITOR,
    )
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.mode is RecoveryMode.ROLLBACK
    assert decision.contract.recovery_status is RecoverySafety.BLOCKED
    assert decision.contract.next_allowed_action is None
    assert decision.permits("revalidate_dependency:dataset") is False


def test_a_human_gated_contract_advertises_no_machine_step(store: SQLiteStorage) -> None:
    """Issue #1388: a REQUEST_HUMAN imposed *after* the plan is built adds no
    human step of its own, so plan.first is still a machine-executable action.

    A consumed authority that never reconciles is one such path; a risk-policy
    escalation has the same shape. Naming that automatic step as the next
    allowed action would hand any caller gating on permits() a green light on a
    run the engine has declared a human must gate -- the human-gate sibling of
    the #1058 fix. Only a step that itself requires a person may be named under
    REQUIRES_HUMAN, so the consumed-authority verdict advertises nothing.
    """
    seed(store)
    record_authority_consumed(store, "run_1", "auth-xyz")

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.contract.recovery_status is RecoverySafety.REQUIRES_HUMAN
    # The plan is real and its first step is automatic -- exactly the shape that
    # used to leak through as a permitted action.
    assert decision.plan.first is not None
    assert decision.plan.first.requires_human is False
    assert decision.contract.next_allowed_action is None
    # The advisory gate agrees, both for the automatic step and for a caller that
    # reads the action straight back out of the contract.
    assert decision.permits(decision.plan.first.action_name) is False
    assert decision.permits(decision.contract.next_allowed_action) is False
    # An auditor still sees the work; only the permission is held until a human
    # clears the gate.
    assert decision.plan.first.action_name in decision.contract.required_actions


def test_a_human_step_is_still_advertised_under_a_human_gated_verdict(
    store: SQLiteStorage,
) -> None:
    """The #1388 guard withholds machine steps, not the human one a plan asks for.

    A REQUEST_HUMAN originating from an unreadable log puts a requires_human step
    first (#385); that step is the gate the verdict is asking for, so it stays
    named and permitted.
    """
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))

    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.plan.first is not None
    assert decision.plan.first.requires_human is True
    assert decision.contract.next_allowed_action == decision.plan.first.action_name
    assert decision.permits(decision.contract.next_allowed_action) is True


def test_contracts_are_deterministic(store: SQLiteStorage) -> None:
    seed(store)
    engine = RecoveryEngine(store)
    first = engine.assess("run_1", current_environment=env("v4")).contract
    second = engine.assess("run_1", current_environment=env("v4")).contract

    assert first.integrity_hash == second.integrity_hash
    assert first.verified == second.verified
    assert first.required_actions == second.required_actions


def test_a_contract_is_sealed_and_tamper_evident(store: SQLiteStorage) -> None:
    seed(store)
    contract = RecoveryEngine(store).assess("run_1", current_environment=env("v4")).contract

    assert verify_contract(contract)
    forged = contract.model_copy(update={"next_allowed_action": "do_whatever_i_want"})
    assert not verify_contract(forged)


def test_an_unsealed_contract_does_not_verify() -> None:
    from continuum.models import RecoveryContract

    assert not verify_contract(
        RecoveryContract(run_id="r", recovery_status=RecoverySafety.SAFE_TO_RESUME)
    )


def test_contracts_render_readably(store: SQLiteStorage) -> None:
    seed(store)
    contract = RecoveryEngine(store).assess("run_1", current_environment=env("v4")).contract
    rendered = render_contract(contract)

    assert "run_id:            run_1" in rendered
    assert "recovery_status:   requires_repair" in rendered
    assert "next_allowed:" in rendered


# --- reporting -------------------------------------------------------------- #


def test_the_decision_renders_a_full_report(store: SQLiteStorage) -> None:
    seed(store, docs=60)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})
    rendered = RecoveryEngine(store).assess("run_1", current_environment=env("v4")).render()

    assert "CONTINUUM RECOVERY" in rendered
    assert "Run: run_1" in rendered
    assert "State validation:" in rendered
    assert "[!!] external dependency dataset" in rendered
    assert "Action ledger:" in rendered
    assert "Recovery decision: REQUEST_HUMAN" in rendered
    assert "Repairs required:" in rendered
    assert "Next permitted action:" in rendered


def test_the_report_names_the_risks_that_triggered_the_verdict(store: SQLiteStorage) -> None:
    """Issue #1424: a risk-driven verdict names the RISK_OBSERVED ids that
    produced it, on both the decision report and the contract rendering, so an
    operator can cite the observation rather than only its consequence."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1",
        EventType.RISK_OBSERVED,
        {"risk_id": "risk-1", "trigger": "meltdown"},
        source=Origin.EXTERNAL_MONITOR,
    )

    decision = RecoveryEngine(store).assess("r1")
    assert decision.contract.triggering_risks, "precondition: no risk drove the verdict"

    rendered = decision.render()
    assert "Triggering risks:" in rendered
    assert decision.contract.triggering_risks[0] in rendered

    contract_rendered = render_contract(decision.contract)
    assert "triggering_risks:" in contract_rendered
    assert decision.contract.triggering_risks[0] in contract_rendered


def test_the_report_omits_a_triggering_risks_section_when_none_drove_the_verdict(
    store: SQLiteStorage,
) -> None:
    """A verdict from drift alone renders no triggering-risks section (#1424):
    the field is the audit link to a risk observation, and an empty list is the
    signal none exists, not a section to fill with a placeholder."""
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert decision.contract.triggering_risks == []
    assert "Triggering risks:" not in decision.render()
    assert "triggering_risks:" not in render_contract(decision.contract)


def test_a_clean_report_says_the_ledger_is_clear(store: SQLiteStorage) -> None:
    seed(store)
    rendered = RecoveryEngine(store).assess("run_1", current_environment=env("v3")).render()
    assert "no uncertain side effects" in rendered
    assert "Recovery decision: RESUME" in rendered


def test_the_decision_explains_itself(store: SQLiteStorage) -> None:
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
    assert decision.rationale
    assert any("repair" in r for r in decision.rationale)


def test_the_repair_count_excludes_verified_components(store: SQLiteStorage) -> None:
    """ "N component(s) need repair" must count only the damaged ones.

    The seeded run reports both VALID components (goal, progress) and
    downgraded ones (dataset, evidence, finding). Counting every status would
    overstate the damage to whoever reads the rationale.
    """
    from continuum.models import StateStatus

    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    statuses = decision.validation.report.statuses
    downgraded = [e for e in statuses if e.status is not StateStatus.VALID]
    verified = [e for e in statuses if e.status is StateStatus.VALID]

    assert verified, "this fixture must contain VALID components for the test to mean anything"
    assert len(downgraded) < len(statuses)

    rationale = next(r for r in decision.rationale if "need repair" in r)
    assert rationale.startswith(f"{len(downgraded)} component(s)")
    assert not rationale.startswith(f"{len(statuses)} component(s)")


def test_assessment_changes_nothing(store: SQLiteStorage) -> None:
    """Recovery decisions must be safe to compute against a live database."""
    seed(store)
    before = store.last_sequence("run_1")
    versions = list(store.list_versions("run_1"))

    RecoveryEngine(store).assess("run_1", current_environment=env("v4"))

    assert store.last_sequence("run_1") == before
    assert list(store.list_versions("run_1")) == versions


def test_lenient_mode_still_never_resumes_over_an_uncertain_side_effect(
    store: SQLiteStorage,
) -> None:
    """Tolerating uncertainty downgrades REQUEST_HUMAN to WAIT, not to RESUME.

    Opting out of strictness may change who resolves the doubt; it must never
    make an unresolved side effect look settled.
    """
    seed(store)
    ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})

    decision = RecoveryEngine(store, strict_unknown=False).assess(
        "run_1", current_environment=env("v3")
    )

    assert decision.mode is RecoveryMode.WAIT
    assert not decision.safe
    assert SEVERITY[decision.mode] > SEVERITY[RecoveryMode.REPAIR_AND_RESUME]
    assert not decision.permits("do_anything_else")
    assert decision.next_allowed_action is not None
    assert decision.next_allowed_action.startswith("reconcile_action:")


def test_strict_unknown_can_be_relaxed(store: SQLiteStorage) -> None:
    seed(store)

    def down() -> str:
        raise ConnectionError("unreachable")

    lenient = RecoveryEngine(store, strict_unknown=False)
    decision = lenient.assess(
        "run_1", current_environment=capture("run_1", CallableProvider({"dataset": down}))
    )
    assert SEVERITY[decision.mode] < SEVERITY[RecoveryMode.REQUEST_HUMAN]


# --- durability ------------------------------------------------------------ #


def test_a_decision_survives_a_process_restart(tmp_path: Path) -> None:
    db = tmp_path / "agent.db"
    with SQLiteStorage(db) as store:
        store.create_run(Run(run_id="run_1", goal="Analyze 100 documents"))
        store.append_event("run_1", EventType.RUN_STARTED, {"goal": "g", "total": 100})
        seed(store, docs=40)
        ActionLedger(store, "run_1").claim("github.create_issue", {"title": "Bug"})

    with SQLiteStorage(db) as store:
        decision = RecoveryEngine(store).assess("run_1", current_environment=env("v4"))
        assert decision.mode is RecoveryMode.REQUEST_HUMAN
        assert decision.state.progress.completed == 40
        assert verify_contract(decision.contract)


def test_self_certified_runs_are_confirmable(store: SQLiteStorage) -> None:
    """Issue #35: an MCP/agent-reported run must be resumable after a human
    confirms its self-reported goal and progress."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )

    blocked = RecoveryEngine(store).assess("r1")
    assert blocked.mode is RecoveryMode.REQUEST_HUMAN
    assert blocked.next_allowed_action == "human_review:goal"

    store.append_event(
        "r1",
        EventType.REVIEW_CONFIRMED,
        {"components": ["goal", "progress"]},
        source=Origin.HUMAN,
    )

    confirmed = RecoveryEngine(store).assess("r1")
    assert confirmed.mode is RecoveryMode.RESUME
    assert confirmed.safe
    assert all(
        e.status is not StateStatus.REQUIRES_REVIEW for e in confirmed.validation.report.statuses
    )


def test_confirmation_survives_compaction(store: SQLiteStorage) -> None:
    """A human confirmation must survive compaction: the confirm event sits in
    the pre-anchor prefix, so the confirm scan has to read the archived
    prefix too, or a confirmed run silently re-escalates to request_human."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )
    store.append_event(
        "r1",
        EventType.REVIEW_CONFIRMED,
        {"components": ["goal", "progress"]},
        source=Origin.HUMAN,
    )

    confirmed = RecoveryEngine(store).assess("r1")
    assert confirmed.mode is RecoveryMode.RESUME

    store.compact_run("r1")
    # The confirm event is archived out of the live tail by the compaction.
    assert not any(e.type is EventType.REVIEW_CONFIRMED for e in store.read_events("r1")), (
        "precondition failed: confirm event still live"
    )

    after = RecoveryEngine(store).assess("r1")
    assert after.mode is RecoveryMode.RESUME
    assert after.safe


def test_risk_trigger_survives_compaction(store: SQLiteStorage) -> None:
    """A risk observed before the anchor must keep driving the verdict once the
    compaction archives it out of the live tail. The risk scan folds the
    archived prefix, so ``triggering_risks`` cannot empty and a policy-mapped
    rollback cannot silently downgrade to something less cautious (#1050)."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )
    store.append_event(
        "r1",
        EventType.RISK_OBSERVED,
        {"risk_id": "r1", "trigger": "meltdown"},
        source=Origin.EXTERNAL_MONITOR,
    )

    before = RecoveryEngine(store).assess("r1")
    assert before.mode is RecoveryMode.ROLLBACK
    assert before.contract.triggering_risks

    store.compact_run("r1")
    # The risk event is archived out of the live tail by the compaction.
    assert not any(e.type is EventType.RISK_OBSERVED for e in store.read_events("r1")), (
        "precondition failed: risk event still live"
    )

    after = RecoveryEngine(store).assess("r1")
    assert after.contract.triggering_risks == before.contract.triggering_risks
    assert after.mode is RecoveryMode.ROLLBACK


def test_liveness_breach_count_survives_compaction(store: SQLiteStorage) -> None:
    """A silence detected before the anchor must still count as a breach once
    the compaction archives it. The breach count folds the archived prefix, so
    it cannot reset to zero and understate how often the run went quiet
    (#1050)."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )
    store.append_event(
        "r1",
        EventType.LIVENESS_SILENCE_DETECTED,
        {"silence_seconds": 300},
        source=Origin.EXTERNAL_MONITOR,
    )

    before = RecoveryEngine(store).assess("r1")
    assert before.contract.liveness["breaches"] == 1

    store.compact_run("r1")
    assert not any(
        e.type is EventType.LIVENESS_SILENCE_DETECTED for e in store.read_events("r1")
    ), "precondition failed: silence event still live"

    after = RecoveryEngine(store).assess("r1")
    assert after.contract.liveness["breaches"] == 1


def test_consumed_authority_survives_compaction(store: SQLiteStorage) -> None:
    """An authority consumed before the anchor must still block resume once the
    compaction archives it. The authority scan folds the archived prefix, so
    the block cannot drop out of the rationale and leave ``resume`` reporting
    safe when the gate would still deny (#1050)."""
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )
    store.append_event(
        "r1",
        EventType.AUTHORITY_CONSUMED,
        {"authority_id": "cred-1", "resource": "dataset"},
        source=Origin.EXTERNAL_AGENT,
    )

    before = RecoveryEngine(store).assess("r1")
    assert before.mode is RecoveryMode.REQUEST_HUMAN
    assert "consumed authority blocks resume" in "; ".join(before.rationale)

    store.compact_run("r1")
    assert not any(e.type is EventType.AUTHORITY_CONSUMED for e in store.read_events("r1")), (
        "precondition failed: authority event still live"
    )

    after = RecoveryEngine(store).assess("r1")
    assert after.mode is RecoveryMode.REQUEST_HUMAN
    assert "consumed authority blocks resume" in "; ".join(after.rationale)


def test_assess_degrades_when_the_archive_read_fails(store: SQLiteStorage) -> None:
    """A failing archive read must not fail assess(): the shared fetch falls
    back to the live log, so a broken archive view degrades to the live-only
    verdict instead of bricking the assessment."""

    class FlakyArchiveView:
        """Raises on the first read_all_events call, like a broken archive."""

        def __init__(self) -> None:
            self._raised = False

        def __getattr__(self, name: str) -> object:
            if name == "read_all_events" and not self._raised:
                self._raised = True
                raise RuntimeError("archive unreadable")
            return getattr(store, name)

    decision = RecoveryEngine(FlakyArchiveView()).assess("run_1")  # type: ignore[arg-type]
    assert decision.mode is RecoveryMode.RESUME


# --- unprojectable logs (issue #383) ---------------------------------------- #


def test_an_unprojectable_log_requests_a_human_and_names_the_break(store: SQLiteStorage) -> None:
    """A poisoned log must produce a verdict, not a pydantic traceback.

    The action tools fold only ACTION_* events, so a run whose projection is
    dead can still authorise real side effects. Recovery has to be able to say
    what is known, where the log stops folding, and that continuing is not a
    decision software may take.
    """
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))

    assert decision.mode is not RecoveryMode.RESUME
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert not decision.safe
    assert decision.contract.recovery_status is RecoverySafety.REQUIRES_HUMAN
    assert "stops folding at sequence" in " ".join(decision.rationale)
    # The verdict covers the last-good prefix only, and says so.
    state = decision.state
    assert state.status is StateStatus.INVALID
    assert state.unprojectable_at_sequence == 26
    assert state.source_sequence == 24


def test_the_contract_names_the_break_as_a_required_action(store: SQLiteStorage) -> None:
    """The structured artifact must carry the break, not just the prose.

    With an empty plan the contract read required_actions=[] and fell through
    to "continue" over a requires_human verdict (#385 review): prose and
    structure disagreeing, with a machine reader most likely to act on the
    structure.
    """
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))

    steps = decision.plan.of_kind(RepairKind.REPAIR_LOG)
    assert len(steps) == 1
    assert steps[0].target == "sequence_26"
    assert steps[0].requires_human
    assert decision.next_allowed_action == "repair_log:sequence_26"
    assert decision.plan.steps[0] is steps[0], "the unreadable log sorts first"
    assert decision.contract.required_actions[0] == "repair_log:sequence_26"
    assert decision.contract.next_allowed_action == "repair_log:sequence_26"


def test_the_degraded_contract_does_not_claim_unqualified_verification(
    store: SQLiteStorage,
) -> None:
    """verified entries were checked against the last-good prefix only."""
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    contract = decision.contract

    assert all(e.startswith("goal (through sequence 24)") for e in contract.verified if e == "goal")
    assert any("projection (invalid" in e for e in contract.invalidated)
    assert any("projection stopped at sequence 26" in e for e in contract.evidence)
    assert verify_contract(contract)


def test_rendered_output_never_offers_continue_on_a_broken_log(store: SQLiteStorage) -> None:
    """'continue' over requires_human reads as permission the gate never gave."""
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    rendered = render_contract(decision.contract)

    assert "continue" not in rendered
    assert "next_allowed:      repair_log:sequence_26" in rendered
    assert "Next permitted action: continue" not in decision.render()
    assert "Next permitted action: repair_log:sequence_26" in decision.render()


def test_guidance_names_the_break_instead_of_the_generic_fallback(store: SQLiteStorage) -> None:
    seed(store)
    store.append_event("run_1", EventType.TASK_UPDATED, {"completed": 999, "failed": 0})

    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))
    steps = human_steps_for(decision, run_id="run_1")

    assert any("stops folding at sequence_26" in s for s in steps)
    assert not any("nothing further is automatable" in s for s in steps)


def test_a_healthy_log_still_resumes_with_degrade_wired_in(store: SQLiteStorage) -> None:
    """The engine now folds with degrade enabled everywhere; a sound log must
    be untouched by that."""
    seed(store)
    decision = RecoveryEngine(store).assess("run_1", current_environment=env("v3"))

    assert decision.mode is RecoveryMode.RESUME
    assert decision.safe
    assert decision.state.status is StateStatus.VALID
    assert decision.state.unprojectable_at_sequence is None
    # Healthy contracts keep their exact shape: bare verified names, no
    # projection entry, and "continue" remains correct under SAFE_TO_RESUME.
    assert decision.contract.verified == ["external_dependency:dataset", "goal", "progress"]
    assert decision.contract.invalidated == []
    assert "next_allowed:      continue" in render_contract(decision.contract)


# --- per-dependency recovery budgets (#1428, #1459) ------------------------ #


def test_flaky_dependency_exhausting_budget_escalates_to_request_human(
    store: SQLiteStorage,
) -> None:
    """A dependency exceeding its recovery budget requests human intervention
    while an untouched core dependency recovers automatically (#1428, #1459)."""
    seed(store)
    store.append_event(
        "run_1",
        EventType.DEPENDENCY_DECLARED,
        {"resource": "ext:weather-api", "version": "v1"},
    )
    CheckpointManager(store).checkpoint(
        "run_1",
        environment=capture(
            "run_1",
            StaticProvider(dataset="v3", **{"ext:weather-api": "v1"}),
        ),
    )

    ledger = RecoveryLedger(MemoryLedgerBackend())
    budgets = {"dependency_budgets": {"ext:weather-api": 2}}

    # Record 2 failed attempts for ext:weather-api, exhausting its ceiling of 2.
    ledger.record_attempt("run_1", dependency="ext:weather-api", dependency_budgets=budgets)
    ledger.record_attempt("run_1", dependency="ext:weather-api", dependency_budgets=budgets)

    engine = RecoveryEngine(store, ledger=ledger, dependency_budgets=budgets)

    # 1. Global assessment when both dataset and weather-api changed:
    # ext:weather-api is exhausted, so the whole decision escalates to REQUEST_HUMAN.
    curr_env = capture(
        "run_1",
        StaticProvider(dataset="v4", **{"ext:weather-api": "v2"}),
    )
    decision_global = engine.assess("run_1", current_environment=curr_env)
    assert decision_global.mode is RecoveryMode.REQUEST_HUMAN
    assert any("ext:weather-api" in r for r in decision_global.rationale)
    # The step for ext:weather-api requires human.
    step_weather = next(s for s in decision_global.plan.steps if s.target == "ext:weather-api")
    assert step_weather.requires_human is True

    # 2. Localized scoped assessment on the healthy/reliable core dependency 'dataset':
    # dataset is not exhausted and was not affected by weather-api's failure, so it recovers
    # automatically with REPAIR_AND_RESUME.
    decision_scoped = engine.assess_scoped(
        "run_1",
        ["dataset"],
        current_environment=capture("run_1", StaticProvider(dataset="v4")),
    )
    assert decision_scoped.mode is RecoveryMode.REPAIR_AND_RESUME
    assert decision_scoped.contract.recovery_status is RecoverySafety.REQUIRES_REPAIR
    assert decision_scoped.contract.next_allowed_action == "revalidate_dependency:dataset"
    assert decision_scoped.plan.first is not None
    assert decision_scoped.plan.first.target == "dataset"
    assert decision_scoped.plan.first.requires_human is False


def test_engine_record_attempt_and_requires_human_delegates(
    store: SQLiteStorage,
) -> None:
    """RecoveryEngine provides helper methods to record attempts and query the human gate."""
    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    budgets = {"dependency_budgets": {"ext:weather-api": 1}}
    engine = RecoveryEngine(store, ledger=ledger, dependency_budgets=budgets)

    assert engine.requires_human("run_1", dependency="ext:weather-api") is False
    count = engine.record_attempt("run_1", dependency="ext:weather-api")
    assert count == 1
    assert engine.requires_human("run_1", dependency="ext:weather-api") is True
    # The run as a whole now sees the scoped escalation as a run-wide block.
    assert engine.requires_human("run_1") is True
    assert engine.requires_human("run_1", dependency="dataset") is False


def test_generic_agent_adapter_per_dependency_budget_and_scoping(
    store: SQLiteStorage,
) -> None:
    """GenericAgentAdapter wires ledger and scoping into resume (#1459)."""
    from continuum.adapters import GenericAgentAdapter

    seed(store)
    store.append_event(
        "run_1",
        EventType.DEPENDENCY_DECLARED,
        {"resource": "ext:sandbox", "version": "v1"},
    )
    CheckpointManager(store).checkpoint(
        "run_1",
        environment=capture(
            "run_1",
            StaticProvider(dataset="v3", **{"ext:sandbox": "v1"}),
        ),
    )

    ledger = RecoveryLedger(MemoryLedgerBackend())
    budgets = {"dependency_budgets": {"ext:sandbox": 1}}
    adapter = GenericAgentAdapter(store, ledger=ledger)

    # Before exhausting budget, resume needs repair.
    curr_env = capture(
        "run_1",
        StaticProvider(dataset="v4", **{"ext:sandbox": "v2"}),
    )
    d1 = adapter.resume("run_1", current_environment=curr_env, dependency_budgets=budgets)
    assert d1.mode is RecoveryMode.REPAIR_AND_RESUME

    # Exhaust ext:sandbox via adapter.record_attempt.
    adapter.record_attempt("run_1", dependency="ext:sandbox", dependency_budgets=budgets)
    assert (
        adapter.requires_human("run_1", dependency="ext:sandbox", dependency_budgets=budgets)
        is True
    )

    # Global resume now escalates to REQUEST_HUMAN.
    d2 = adapter.resume("run_1", current_environment=curr_env, dependency_budgets=budgets)
    assert d2.mode is RecoveryMode.REQUEST_HUMAN

    # Scoped resume on dataset succeeds automatically.
    d3 = adapter.resume(
        "run_1",
        scope=["dataset"],
        current_environment=capture("run_1", StaticProvider(dataset="v4")),
        dependency_budgets=budgets,
    )
    assert d3.mode is RecoveryMode.REPAIR_AND_RESUME
    assert d3.contract.next_allowed_action == "revalidate_dependency:dataset"


def test_engine_and_adapter_forward_action_type(store: SQLiteStorage) -> None:
    """RecoveryEngine and GenericAgentAdapter forward action_type to RecoveryLedger (#1428)."""
    from continuum.adapters import GenericAgentAdapter

    ledger = RecoveryLedger(MemoryLedgerBackend())
    engine = RecoveryEngine(store, ledger=ledger)
    budgets = {"dependency_budgets": {"ext:weather-api": 2, "ext:payments": 5}}

    # Via RecoveryEngine with action_type only (no explicit dependency)
    assert (
        engine.record_attempt(
            "run_1",
            action_type="ext:weather-api",
            dependency_budgets=budgets,
        )
        == 1
    )
    assert (
        engine.requires_human(
            "run_1",
            action_type="ext:weather-api",
            dependency_budgets=budgets,
        )
        is False
    )

    # Via GenericAgentAdapter with positional action_type
    adapter = GenericAgentAdapter(store, ledger=ledger)
    assert (
        adapter.record_attempt(
            "run_1",
            "ext:weather-api",
            dependency_budgets=budgets,
        )
        == 2
    )
    assert (
        adapter.requires_human(
            "run_1",
            action_type="ext:weather-api",
            dependency_budgets=budgets,
        )
        is True
    )

    # Other dependencies are independent and unblocked
    assert (
        adapter.requires_human(
            "run_1",
            action_type="ext:payments",
            dependency_budgets=budgets,
        )
        is False
    )

    # Positional and keyword action_type with explicit dependency
    assert (
        engine.record_attempt(
            "run_1",
            "send_invoice",
            dependency="ext:payments",
            dependency_budgets=budgets,
        )
        == 1
    )
    assert (
        engine.requires_human(
            "run_1",
            action_type="send_invoice",
            dependency="ext:payments",
            dependency_budgets=budgets,
        )
        is False
    )


# --- confirmation skip, scope defaults, budget autoload, ledger guards (#2122) --- #
#
# The registry-digest reconciliation arm of the confirmation scan is owned by
# #1967 and deliberately not pinned here.


def _seed_self_certified_confirm(
    store: SQLiteStorage, payload: dict[str, object], source: Origin
) -> None:
    store.create_run(Run(run_id="r1", goal="do X"))
    store.append_event("r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT)
    store.append_event(
        "r1", EventType.TASK_UPDATED, {"completed": 1, "failed": 0}, source=Origin.EXTERNAL_AGENT
    )
    store.append_event("r1", EventType.REVIEW_CONFIRMED, payload, source=source)


def _status_of(decision: RecoveryDecision, component: Component) -> StateStatus:
    entry = next(e for e in decision.validation.report.statuses if e.component is component)
    return entry.status


@pytest.mark.parametrize(
    "source",
    [
        Origin.EXTERNAL_AGENT,
        Origin.DETERMINISTIC,
        Origin.LLM,
        Origin.IMPORTED,
        Origin.EXTERNAL_MONITOR,
    ],
)
def test_non_human_review_confirmed_clears_nothing(store: SQLiteStorage, source: Origin) -> None:
    """Only a human confirmation clears self-certification (#201, #2122).

    This fails if the Origin.HUMAN skip in the confirmation scan is removed:
    every non-human confirmation below would then clear goal and progress.
    """
    _seed_self_certified_confirm(store, {"components": ["goal", "progress"]}, source)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.REQUIRES_REVIEW
    assert _status_of(decision, Component.PROGRESS) is StateStatus.REQUIRES_REVIEW
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.contract.next_allowed_action == "human_review:goal"


def test_human_confirmation_without_scope_confirms_goal_and_progress_only(
    store: SQLiteStorage,
) -> None:
    """No components and no scope field: the legacy default clears exactly
    goal and progress (#2122)."""
    _seed_self_certified_confirm(store, {}, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.VALID
    assert _status_of(decision, Component.PROGRESS) is StateStatus.VALID
    assert all(e.status is StateStatus.VALID for e in decision.validation.report.statuses)
    assert decision.mode is RecoveryMode.RESUME


def test_human_confirmation_scoped_to_decision_clears_neither_goal_nor_progress(
    store: SQLiteStorage,
) -> None:
    _seed_self_certified_confirm(store, {"components": ["decision"]}, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.REQUIRES_REVIEW
    assert _status_of(decision, Component.PROGRESS) is StateStatus.REQUIRES_REVIEW
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert decision.contract.next_allowed_action == "human_review:goal"


@pytest.mark.parametrize(
    ("payload", "goal", "progress"),
    [
        ({"scope": ["progress"]}, StateStatus.REQUIRES_REVIEW, StateStatus.VALID),
        ({"components": "goal"}, StateStatus.VALID, StateStatus.REQUIRES_REVIEW),
        ({"components": " Goal "}, StateStatus.VALID, StateStatus.REQUIRES_REVIEW),
        ({"components": None, "scope": ["goal"]}, StateStatus.VALID, StateStatus.REQUIRES_REVIEW),
        ({"components": ["GOAL", " Progress "]}, StateStatus.VALID, StateStatus.VALID),
    ],
)
def test_human_confirmation_scope_spellings(
    store: SQLiteStorage, payload: dict[str, object], goal: StateStatus, progress: StateStatus
) -> None:
    """The scope key, a bare string, and case/space normalisation all narrow
    the confirmation to the named components (#2122)."""
    _seed_self_certified_confirm(store, payload, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is goal
    assert _status_of(decision, Component.PROGRESS) is progress


@pytest.mark.parametrize(
    ("payload", "goal", "progress"),
    [
        ({"components": ["goal", 7]}, StateStatus.VALID, StateStatus.REQUIRES_REVIEW),
        ({"components": [7, "progress"]}, StateStatus.REQUIRES_REVIEW, StateStatus.VALID),
        ({"components": ["goal", None, "progress"]}, StateStatus.VALID, StateStatus.VALID),
        ({"components": ["goal", ["progress"]]}, StateStatus.VALID, StateStatus.REQUIRES_REVIEW),
    ],
)
def test_non_string_scope_entries_coerced_via_str_not_raised(
    store: SQLiteStorage, payload: dict[str, object], goal: StateStatus, progress: StateStatus
) -> None:
    """A malformed scope list must not blow up assess: entries are coerced
    with str() (a nested list becomes the literal token "['progress']" and so
    clears nothing) and None entries are dropped (#2122)."""
    _seed_self_certified_confirm(store, payload, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is goal
    assert _status_of(decision, Component.PROGRESS) is progress


@pytest.mark.parametrize(
    "payload",
    [
        {"components": 7},
        {"components": 0},
        {"components": {"goal": True}},
        {"components": []},
        {"components": ""},
    ],
)
def test_unexpected_or_empty_scope_type_falls_back_to_goal_and_progress(
    store: SQLiteStorage, payload: dict[str, object]
) -> None:
    """A components value that is neither a string nor a sequence (7, a dict),
    and the falsy values (0, [], ""), fall back to ["goal", "progress"]
    instead of raising (#2122)."""
    _seed_self_certified_confirm(store, payload, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.VALID
    assert _status_of(decision, Component.PROGRESS) is StateStatus.VALID
    assert decision.mode is RecoveryMode.RESUME


def test_blank_string_scope_confirms_nothing(store: SQLiteStorage) -> None:
    """A whitespace-only string is truthy, so it takes the string arm, strips
    to no tokens, and confirms nothing -- unlike "" above, which falls back
    to the default (#2122)."""
    _seed_self_certified_confirm(store, {"components": " "}, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.REQUIRES_REVIEW
    assert _status_of(decision, Component.PROGRESS) is StateStatus.REQUIRES_REVIEW
    assert decision.mode is RecoveryMode.REQUEST_HUMAN


def test_empty_components_does_not_fall_through_to_scope_key(store: SQLiteStorage) -> None:
    """components=[] is not None, so the scope key is never consulted; the
    falsy arm then defaults to goal and progress (#2122)."""
    _seed_self_certified_confirm(store, {"components": [], "scope": ["goal"]}, Origin.HUMAN)

    decision = RecoveryEngine(store).assess("r1")

    assert _status_of(decision, Component.GOAL) is StateStatus.VALID
    assert _status_of(decision, Component.PROGRESS) is StateStatus.VALID
    assert decision.mode is RecoveryMode.RESUME


def test_engine_without_ledger_record_attempt_raises_requires_human_false(
    store: SQLiteStorage,
) -> None:
    """The ledger-absent guards are asymmetric on purpose (#2122): recording
    an attempt with nowhere to record it raises, while asking whether a
    budget is exhausted answers False (no ledger, no known exhaustion)."""
    engine = RecoveryEngine(store)

    with pytest.raises(RuntimeError) as excinfo:
        engine.record_attempt("run_1")
    assert str(excinfo.value) == "RecoveryEngine was initialized without a RecoveryLedger"

    assert engine.requires_human("run_1") is False
    assert engine.requires_human("run_1", dependency="dataset") is False
    assert engine.requires_human("run_1", action_type="send_invoice") is False


def _point_budgets_at(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr("continuum.budgets.DEFAULT_BUDGETS_PATH", str(path))


def test_assess_autoload_missing_registry_keeps_default_ceiling_of_three(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No budgets file on disk: load_budgets returns {}, so the run-wide
    ceiling is the fallback of three attempts (#2122)."""
    registry = tmp_path / "absent.json"
    _point_budgets_at(monkeypatch, registry)
    assert load_budgets(registry) == {}

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1")
    ledger.record_attempt("run_1")
    engine = RecoveryEngine(store, ledger=ledger)

    decision = engine.assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.RESUME

    ledger.record_attempt("run_1")
    exhausted = engine.assess("run_1", current_environment=env("v3"))
    assert exhausted.mode is RecoveryMode.REQUEST_HUMAN
    assert any("recovery budget exhausted for run" in r for r in exhausted.rationale)


def test_assess_autoload_honours_default_max_attempts_from_registry(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid registry's default_max_attempts of 1 exhausts on the first
    run-wide attempt, where the missing-file fallback of three would not
    (#2122)."""
    registry = tmp_path / "budgets.json"
    registry.write_text(json.dumps({"default_max_attempts": 1}), encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1")
    engine = RecoveryEngine(store, ledger=ledger)

    decision = engine.assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert any("recovery budget exhausted for run" in r for r in decision.rationale)


def test_engine_autoload_run_wide_ceiling_diverges_from_direct_ledger_query(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Characterises a current divergence (#2122): assess autoloads the
    registry and applies its default run-wide, so one attempt exhausts it.
    The direct ledger run-wide query does not autoload (its ceiling stays
    the fallback of three); only the dependency spelling autoloads there.
    If the two sides are ever unified, this test should change with them."""
    registry = tmp_path / "budgets.json"
    registry.write_text(json.dumps({"default_max_attempts": 1}), encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1")

    engine_decision = RecoveryEngine(store, ledger=ledger).assess(
        "run_1", current_environment=env("v3")
    )
    assert engine_decision.mode is RecoveryMode.REQUEST_HUMAN
    assert ledger.requires_human("run_1") is False
    assert ledger.budget("run_1").max_attempts == 3
    assert ledger.budget("run_1", dependency="dataset").max_attempts == 1


def test_assess_autoload_unreadable_registry_swallowed_fallback_ceiling(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A malformed registry raises in load_budgets; assess substitutes None
    and the fallback ceiling of three still applies (#2122)."""
    registry = tmp_path / "budgets.json"
    registry.write_text("{not json", encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)
    with pytest.raises(BudgetConfigError):
        load_budgets(registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1")
    engine = RecoveryEngine(store, ledger=ledger)

    decision = engine.assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.RESUME

    ledger.record_attempt("run_1")
    ledger.record_attempt("run_1")
    exhausted = engine.assess("run_1", current_environment=env("v3"))
    assert exhausted.mode is RecoveryMode.REQUEST_HUMAN
    assert any("recovery budget exhausted for run" in r for r in exhausted.rationale)


def test_assess_autoload_matches_ledger_dependency_autoload_valid_registry(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine-side autoload twin of #2058: a registry ceiling of 1 for
    dataset escalates on both the ledger query and the assessment (#2122)."""
    registry = tmp_path / "budgets.json"
    registry.write_text(json.dumps({"dependency_budgets": {"dataset": 1}}), encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    assert ledger.requires_human("run_1", dependency="dataset") is False
    ledger.record_attempt("run_1", dependency="dataset")
    assert ledger.requires_human("run_1", dependency="dataset") is True

    decision = RecoveryEngine(store, ledger=ledger).assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.REQUEST_HUMAN
    assert any("recovery budget exhausted for dependency: dataset" in r for r in decision.rationale)


def test_assess_autoload_matches_ledger_dependency_autoload_missing_registry(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing registry, dependency spelling: both sides keep the fallback
    ceiling of three (#2122, twin of #2058)."""
    _point_budgets_at(monkeypatch, tmp_path / "absent.json")

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1", dependency="dataset")
    ledger.record_attempt("run_1", dependency="dataset")
    assert ledger.requires_human("run_1", dependency="dataset") is False
    engine = RecoveryEngine(store, ledger=ledger)
    assert engine.assess("run_1", current_environment=env("v3")).mode is RecoveryMode.RESUME

    ledger.record_attempt("run_1", dependency="dataset")
    assert ledger.requires_human("run_1", dependency="dataset") is True
    exhausted = engine.assess("run_1", current_environment=env("v3"))
    assert exhausted.mode is RecoveryMode.REQUEST_HUMAN
    assert any(
        "recovery budget exhausted for dependency: dataset" in r for r in exhausted.rationale
    )


def test_assess_autoload_matches_ledger_dependency_autoload_unreadable_registry(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed registry, dependency spelling: both sides swallow the error
    and keep the fallback ceiling (#2122, twin of #2058)."""
    registry = tmp_path / "budgets.json"
    registry.write_text("{not json", encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1", dependency="dataset")
    assert ledger.requires_human("run_1", dependency="dataset") is False

    decision = RecoveryEngine(store, ledger=ledger).assess("run_1", current_environment=env("v3"))
    assert decision.mode is RecoveryMode.RESUME


def test_explicit_budgets_suppress_assess_autoload(
    store: SQLiteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When budgets are supplied (per call or at construction) the registry
    is not autoloaded, so its ceiling of 1 never applies (#2122)."""
    registry = tmp_path / "budgets.json"
    registry.write_text(json.dumps({"default_max_attempts": 1}), encoding="utf-8")
    _point_budgets_at(monkeypatch, registry)

    seed(store)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    ledger.record_attempt("run_1")
    generous = {"default_max_attempts": 3}

    plain = RecoveryEngine(store, ledger=ledger).assess("run_1", current_environment=env("v3"))
    assert plain.mode is RecoveryMode.REQUEST_HUMAN

    per_call = RecoveryEngine(store, ledger=ledger).assess(
        "run_1", current_environment=env("v3"), dependency_budgets=generous
    )
    assert per_call.mode is RecoveryMode.RESUME

    at_construction = RecoveryEngine(store, ledger=ledger, dependency_budgets=generous).assess(
        "run_1", current_environment=env("v3")
    )
    assert at_construction.mode is RecoveryMode.RESUME
