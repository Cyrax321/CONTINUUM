"""Branch-level tests for recovery guidance rendering."""

from __future__ import annotations

from dataclasses import replace

import pytest

from continuum.actions import ActionLedger
from continuum.events import EventType
from continuum.models import (
    Component,
    ComponentValidationEntry,
    Origin,
    RecoveryMode,
    Run,
    StateStatus,
)
from continuum.recovery.engine import RecoveryDecision, RecoveryEngine
from continuum.recovery.guidance import human_steps_for, self_report_guidance
from continuum.recovery.planner import RepairKind, RepairPlan, RepairStep
from continuum.storage import SQLiteStorage


def _make_decision(
    *, external_report: bool = False, uncertain_action: bool = False
) -> RecoveryDecision:
    with SQLiteStorage(":memory:") as storage:
        storage.create_run(Run(run_id="run_1", goal="Deploy the service"))
        storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "Deploy the service"})
        if external_report:
            storage.append_event(
                "run_1",
                EventType.TASK_UPDATED,
                {"completed": 1, "total": 2, "pending": 1, "failed": 0},
                source=Origin.EXTERNAL_AGENT,
            )
        if uncertain_action:
            ActionLedger(storage, "run_1").claim("send_invoice", {}, key="invoice:1")
        return RecoveryEngine(storage).assess("run_1")


def _with_steps(decision: RecoveryDecision, *steps: RepairStep) -> RecoveryDecision:
    return replace(
        decision,
        mode=RecoveryMode.REPAIR_AND_RESUME,
        plan=RepairPlan(steps=list(steps)),
    )


def _step(kind: RepairKind, target: str, reason: str = "") -> RepairStep:
    return RepairStep(kind=kind, target=target, reason=reason)


def test_self_report_guidance_empty_when_not_request_human() -> None:
    decision = _make_decision(external_report=True)
    assert decision.mode is RecoveryMode.REQUEST_HUMAN

    decision = replace(decision, mode=RecoveryMode.RESUME)

    assert self_report_guidance(decision) == {}


def test_self_report_guidance_empty_when_uncertain_actions() -> None:
    decision = _make_decision(external_report=True)
    unresolved = _make_decision(uncertain_action=True)
    assert unresolved.uncertain_actions
    decision = replace(decision, uncertain_actions=unresolved.uncertain_actions)
    assert decision.mode is RecoveryMode.REQUEST_HUMAN

    assert self_report_guidance(decision) == {}


@pytest.mark.parametrize(
    ("component", "status"),
    [
        (Component.GOAL, StateStatus.STALE),
        (Component.EXTERNAL_DEPENDENCY, StateStatus.REQUIRES_REVIEW),
    ],
    ids=["self-report-component-with-stale-status", "other-component-with-review-status"],
)
def test_self_report_guidance_empty_when_other_blocking(
    component: Component, status: StateStatus
) -> None:
    decision = _make_decision(external_report=True)
    statuses = [
        *decision.validation.report.statuses,
        ComponentValidationEntry(
            component=component,
            status=status,
            detail="the pinned version changed",
        ),
    ]
    report = decision.validation.report.model_copy(update={"statuses": statuses})
    decision = replace(decision, validation=replace(decision.validation, report=report))

    assert self_report_guidance(decision) == {}


def test_self_report_guidance_empty_without_blocking_statuses() -> None:
    decision = _make_decision(external_report=True)
    assert decision.mode is RecoveryMode.REQUEST_HUMAN

    report = decision.validation.report.model_copy(update={"statuses": []})
    decision = replace(decision, validation=replace(decision.validation, report=report))

    assert self_report_guidance(decision) == {}


def test_self_report_guidance_returns_text_when_only_self_report() -> None:
    decision = _make_decision(external_report=True)
    blocking = [
        entry
        for entry in decision.validation.report.statuses
        if entry.status is not StateStatus.VALID
    ]
    assert blocking
    assert all(
        entry.component in (Component.GOAL, Component.PROGRESS)
        and entry.status is StateStatus.REQUIRES_REVIEW
        for entry in blocking
    )

    guidance = self_report_guidance(decision)

    assert set(guidance) == {"self_report_guidance"}
    assert "Nothing is wrong with this run" in guidance["self_report_guidance"]
    assert "continuum confirm run_1" in guidance["self_report_guidance"]


def test_human_steps_for_reconcile_action_with_probe() -> None:
    decision = _make_decision(uncertain_action=True)
    action = decision.uncertain_actions[0]
    decision = replace(
        decision,
        uncertain_actions=(action.model_copy(update={"external_id": "invoice-123"}),),
    )
    decision = _with_steps(decision, _step(RepairKind.RECONCILE_ACTION, action.action_id))

    steps = human_steps_for(decision, run_id="run_1", probed_types=["send_invoice"])

    assert steps == [
        "a probe is registered for 'send_invoice': run `continuum reconcile run_1` to settle it automatically"
    ]


def test_human_steps_for_reconcile_action_without_probe() -> None:
    decision = _make_decision(uncertain_action=True)
    action = decision.uncertain_actions[0]
    action = action.model_copy(update={"external_id": "invoice-123"})
    decision = replace(decision, uncertain_actions=(action,))
    decision = _with_steps(decision, _step(RepairKind.RECONCILE_ACTION, action.action_id))

    steps = human_steps_for(decision, run_id="run_1", reconcilers_path="config/reconcilers.json")

    assert len(steps) == 1
    assert "send_invoice" in steps[0]
    assert "invoice-123" in steps[0]
    assert f"continuum_reconcile_action(run_id=run_1, action_key={action.action_id}" in steps[0]
    assert "no probe registered in config/reconcilers.json" in steps[0]


def test_human_steps_for_human_review_registry() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.HUMAN_REVIEW, "registry"))

    steps = human_steps_for(decision, run_id="run_1")

    assert steps == [
        "repair unreadable constraints registry file (.continuum/constraints.json), "
        "then rerun `continuum validate run_1`"
    ]


@pytest.mark.parametrize(
    ("target", "pin_status"),
    [("pin:retention", False), ("retention", True)],
    ids=["pin-target", "pin-component-status"],
)
def test_human_steps_for_human_review_pin(target: str, pin_status: bool) -> None:
    decision = _make_decision()
    if pin_status:
        statuses = [
            *decision.validation.report.statuses,
            ComponentValidationEntry(
                component=Component.PIN,
                component_id=target,
                status=StateStatus.REQUIRES_REVIEW,
            ),
        ]
        report = decision.validation.report.model_copy(update={"statuses": statuses})
        decision = replace(decision, validation=replace(decision.validation, report=report))
    decision = _with_steps(decision, _step(RepairKind.HUMAN_REVIEW, target))

    steps = human_steps_for(decision, run_id="run_1")

    assert steps == [
        "operator confirmation required for missing or unverified constraint pin 'retention': "
        "inspect compliance, then run `continuum confirm run_1 --scope pin`"
    ]


def test_human_steps_for_human_review_other() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.HUMAN_REVIEW, "goal"))

    assert human_steps_for(decision, run_id="run_1") == [
        "verify goal yourself, then run `continuum confirm run_1`"
    ]


def test_human_steps_for_reconcile_file() -> None:
    decision = _with_steps(
        _make_decision(),
        _step(RepairKind.RECONCILE_FILE, "src/config.json", "digest changed"),
    )

    assert human_steps_for(decision, run_id="run_1") == [
        "src/config.json no longer matches the digest recorded for it (digest changed); "
        "read it, account for the change, then re-checkpoint run_1"
    ]


def test_human_steps_for_repair_log() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REPAIR_LOG, "event_7"))

    steps = human_steps_for(decision, run_id="run_1")

    assert "continuum verify run_1" in steps[0]
    assert "event_7" in steps[0]
    assert "no amend surface exists yet" in steps[0]


def test_human_steps_for_revalidate_dependency() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REVALIDATE_DEPENDENCY, "python"))

    assert human_steps_for(decision, run_id="run_1") == [
        "re-pin dependency 'python': rerun with `--env python=<current version>` "
        "after confirming its real version"
    ]


def test_human_steps_for_rederive_evidence() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REDERIVE_EVIDENCE, "evidence_1"))

    assert human_steps_for(decision, run_id="run_1") == [
        "re-derive evidence_1 from its source, then re-validate"
    ]


def test_human_steps_for_rederive_finding() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REDERIVE_FINDING, "finding_1"))

    assert human_steps_for(decision, run_id="run_1") == [
        "re-derive finding_1 from its source, then re-validate"
    ]


def test_human_steps_for_review_decision() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REVIEW_DECISION, "decision_1"))

    assert human_steps_for(decision, run_id="run_1") == [
        "review decision decision_1: confirm it still holds, then re-validate"
    ]


def test_human_steps_for_replan_excluding() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REPLAN_EXCLUDING, "step_4"))

    assert human_steps_for(decision, run_id="run_1") == [
        "replan excluding the repeating trajectory at step_4: "
        "re-plan without it, then re-validate before continuing"
    ]


def test_human_steps_for_renew_approval() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.RENEW_APPROVAL, "approval_1"))

    assert human_steps_for(decision, run_id="run_1") == [
        "obtain a fresh approval for approval_1, then record it via MCP"
    ]


def test_human_steps_for_revalidate_model_state() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.REVALIDATE_MODEL_STATE, "model_1"))

    assert human_steps_for(decision, run_id="run_1") == [
        "confirm which model resumes this work, then pass `--model <name>`"
    ]


def test_human_steps_for_empty_non_resume() -> None:
    decision = replace(_make_decision(), mode=RecoveryMode.ABORT)

    assert human_steps_for(decision, run_id="run_1") == [
        "inspect the contract above; nothing further is automatable here"
    ]


def test_human_steps_for_gate_configured() -> None:
    decision = _with_steps(_make_decision(), _step(RepairKind.RENEW_APPROVAL, "approval_1"))

    steps = human_steps_for(
        decision, run_id="run_1", gate_configured=True, gate_path=".continuum/custom-gate.json"
    )

    assert steps[-1] == (
        "gate active (.continuum/custom-gate.json): route new side effects through "
        "continuum_intercept_action before performing them"
    )
