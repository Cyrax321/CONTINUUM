"""Pure in-memory replay and simulation engine for repair plans (issue #2175).

Simulates executing a ``RepairPlan`` against a sandboxed copy of a run's
storage without mutating the real run log, re-projects state through
:func:`continuum.state.semantic.project`, computes :func:`diff_states`, and
re-assesses recoverability via :class:`continuum.recovery.engine.RecoveryEngine`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from continuum.actions.ledger import ActionLedger
from continuum.environment.snapshot import capture
from continuum.events import EventType
from continuum.models import (
    Action,
    EnvironmentSnapshot,
    EnvResource,
    Origin,
    RecoveryMode,
    SemanticState,
    StateCheckpoint,
    StateDiff,
)
from continuum.recovery.engine import RecoveryDecision, RecoveryEngine
from continuum.recovery.planner import RepairKind, RepairPlan, RepairStep
from continuum.state.diff import diff_states, render_diff
from continuum.state.semantic import project
from continuum.storage.base import Storage
from continuum.storage.sqlite import SQLiteStorage

__all__ = [
    "SimulatedStepResult",
    "SimulationOutcome",
    "load_repair_plan",
    "parse_repair_plan",
    "simulate_recovery",
]


@dataclass(frozen=True)
class SimulatedStepResult:
    """Outcome of simulating one ``RepairStep`` inside the sandbox."""

    kind: str
    target: str
    applied: bool
    detail: str
    events_added: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "applied": self.applied,
            "detail": self.detail,
            "events_added": list(self.events_added),
        }


@dataclass(frozen=True)
class SimulationOutcome:
    """Full result of simulating a repair plan against a run."""

    run_id: str
    pre_mode: RecoveryMode
    post_mode: RecoveryMode
    would_resume: bool
    safe: bool
    plan: RepairPlan
    step_results: tuple[SimulatedStepResult, ...]
    current_state: SemanticState
    simulated_state: SemanticState
    diff: StateDiff
    post_decision: RecoveryDecision
    new_decisions: tuple[str, ...] = field(default_factory=tuple)
    new_findings: tuple[str, ...] = field(default_factory=tuple)
    new_evidence: tuple[str, ...] = field(default_factory=tuple)
    remaining_uncertain_actions: tuple[Action, ...] = field(default_factory=tuple)
    estimated_progress: dict[str, int] = field(default_factory=dict)

    def render(self) -> str:
        """Render a human-readable simulation report."""
        lines = [
            "CONTINUUM RECOVERY SIMULATION (read-only sandbox)",
            "",
            f"Run:             {self.run_id}",
            f"Pre-repair mode: {self.pre_mode.value.upper()}",
            f"Post-repair mode:{' '}{self.post_mode.value.upper()}",
            f"Would resume:    {'yes (safe)' if self.would_resume else 'no'}",
            f"Estimated prog:  {self.estimated_progress.get('completed', 0)}/"
            f"{self.estimated_progress.get('total') or '?'} completed "
            f"({self.estimated_progress.get('pending', 0)} pending, "
            f"{self.estimated_progress.get('failed', 0)} failed)",
        ]
        if self.step_results:
            lines += ["", "Simulated steps:"]
            for step in self.step_results:
                mark = "[ok]" if step.applied else "[!!]"
                lines.append(f"  {mark} {step.kind}:{step.target} - {step.detail}")
        else:
            lines += ["", "Simulated steps: (none)"]

        lines += ["", "State diff:", render_diff(self.diff)]

        if self.remaining_uncertain_actions:
            lines += ["", "Remaining uncertain actions:"]
            for act in self.remaining_uncertain_actions:
                lines.append(f"  [!!] {act.action_type} ({act.action_id[:14]})")

        if self.post_decision.rationale:
            lines += ["", "Post-repair rationale:"]
            for reason in self.post_decision.rationale:
                lines.append(f"  - {reason}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the simulation outcome for CLI --json or MCP output."""
        return {
            "run_id": self.run_id,
            "simulated": True,
            "mutated_real_run": False,
            "pre_mode": self.pre_mode.value,
            "post_mode": self.post_mode.value,
            "would_resume": self.would_resume,
            "safe": self.safe,
            "simulated_steps": [s.to_dict() for s in self.step_results],
            "estimated_progress": dict(self.estimated_progress),
            "new_decisions": list(self.new_decisions),
            "new_findings": list(self.new_findings),
            "new_evidence": list(self.new_evidence),
            "remaining_uncertain_actions": [
                {
                    "action_id": a.action_id,
                    "action_type": a.action_type,
                    "status": a.status.value,
                }
                for a in self.remaining_uncertain_actions
            ],
            "diff": self.diff.model_dump(mode="json"),
            "diff_text": render_diff(self.diff),
            "simulated_state": {
                "version": self.simulated_state.version,
                "source_sequence": self.simulated_state.source_sequence,
                "status": self.simulated_state.status.value,
                "progress": dict(self.estimated_progress),
            },
            "decision": {
                "mode": self.post_decision.mode.value,
                "safe": self.post_decision.safe,
                "next_allowed_action": self.post_decision.next_allowed_action,
                "rationale": list(self.post_decision.rationale),
                "repairs": [s.action_name for s in self.post_decision.plan.steps],
                "contract": self.post_decision.contract.model_dump(mode="json"),
            },
        }


def _parse_step(raw_step: Any) -> RepairStep:
    if isinstance(raw_step, RepairStep):
        return raw_step
    if isinstance(raw_step, str):
        if ":" not in raw_step:
            raise ValueError(f"invalid step string {raw_step!r}; expected '<repair_kind>:<target>'")
        kind_raw, target = raw_step.split(":", 1)
        return RepairStep(kind=RepairKind(kind_raw), target=target)
    if isinstance(raw_step, Mapping):
        if "kind" in raw_step and "target" in raw_step:
            return RepairStep(
                kind=RepairKind(str(raw_step["kind"])),
                target=str(raw_step["target"]),
                reason=str(raw_step.get("reason", "")),
                blocking=bool(raw_step.get("blocking", True)),
                requires_human=bool(raw_step.get("requires_human", False)),
                scope=raw_step.get("scope"),
            )
        action = raw_step.get("action")
        if isinstance(action, str) and ":" in action:
            kind_raw, target = action.split(":", 1)
            return RepairStep(
                kind=RepairKind(kind_raw),
                target=target,
                reason=str(raw_step.get("reason", "")),
                requires_human=bool(raw_step.get("requires_human", False)),
            )
    raise ValueError(f"invalid repair step entry: {raw_step!r}")


def parse_repair_plan(raw: Any) -> tuple[RepairPlan, dict[str, Any]]:
    """Parse a repair plan and optional simulation overrides from decoded JSON."""
    overrides: dict[str, Any] = {}
    if isinstance(raw, RepairPlan):
        return raw, overrides

    if isinstance(raw, list):
        return RepairPlan(steps=[_parse_step(item) for item in raw]), overrides

    if not isinstance(raw, Mapping):
        raise ValueError(f"repair plan must be a JSON object or list, got {type(raw).__name__}")

    for key in ("action_outcomes", "outcomes", "dependency_versions", "model"):
        if key in raw:
            overrides[key] = raw[key]

    if "steps" in raw:
        raw_steps = raw["steps"]
    elif "plan" in raw:
        nested = raw["plan"]
        if isinstance(nested, Mapping) and "steps" in nested:
            raw_steps = nested["steps"]
        elif isinstance(nested, list):
            raw_steps = nested
        else:
            raise ValueError("plan['plan'] must be a list or object with 'steps'")
    elif "repairs" in raw:
        raw_steps = raw["repairs"]
    else:
        raise ValueError("plan JSON must contain 'steps', 'plan', or 'repairs'")

    if not isinstance(raw_steps, list):
        raise ValueError("repair steps must be a list")

    return RepairPlan(steps=[_parse_step(item) for item in raw_steps]), overrides


def load_repair_plan(path: Path) -> tuple[RepairPlan, dict[str, Any]]:
    """Load a repair plan JSON file from disk."""
    import json

    if not path.exists():
        raise FileNotFoundError(f"repair plan file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc})") from exc
    return parse_repair_plan(raw)


def _clone_run_to_sandbox(
    storage: Storage,
    run_id: str,
    *,
    drop_event_ids: set[str] = frozenset(),  # type: ignore[assignment]
) -> SQLiteStorage:
    """Copy one run's history and checkpoints into a fresh in-memory SQLite store."""
    run = storage.get_run(run_id)
    events = [
        ev
        for ev in storage.read_all_events(run_id)
        if ev.type is not EventType.EVENT_LOG_ANCHORED and ev.event_id not in drop_event_ids
    ]
    checkpoints = storage.list_checkpoints(run_id)

    sandbox = SQLiteStorage(":memory:")
    sandbox.create_run(run)
    for ev in events:
        sandbox.append_event(
            run_id,
            ev.type,
            dict(ev.payload),
            causer_event_id=ev.causer_event_id,
            source=ev.source,
        )
    sandbox_events = sandbox.read_all_events(run_id)
    head_seq = sandbox_events[-1].sequence if sandbox_events else 0
    for cp in checkpoints:
        try:
            ver_state = storage.get_version(run_id, cp.version)
            adjusted_seq = min(ver_state.source_sequence, head_seq)
            cloned_state = ver_state.model_copy(update={"source_sequence": adjusted_seq})
            sandbox.put_version(cloned_state, reason=cp.trigger, force=True)
            sandbox.put_checkpoint(cp.model_copy(update={"state": cloned_state}))
        except Exception:
            continue
    return sandbox


def _seal_sandbox_checkpoint(
    sandbox: SQLiteStorage,
    run_id: str,
    state: SemanticState,
    *,
    environment: EnvironmentSnapshot | None,
    reason: str,
) -> None:
    """Persist an in-memory simulated checkpoint without touching host resume files."""
    version = sandbox.put_version(state, reason=reason, force=False)
    checkpoint = StateCheckpoint(
        run_id=run_id,
        version=version,
        trigger="manual",
        reason=reason,
        state=state.model_copy(update={"version": version}),
        environment=environment,
    ).sealed()
    stored = sandbox.put_checkpoint(checkpoint)
    sandbox.append_event(
        run_id,
        EventType.STATE_CHECKPOINTED,
        {
            "checkpoint_id": stored.checkpoint_id,
            "version": version,
            "trigger": "manual",
            "reason": reason,
            "source_sequence": state.source_sequence,
            "integrity_hash": stored.integrity_hash,
        },
        source=Origin.DETERMINISTIC,
    )


def _copy_environment_with_overrides(
    run_id: str,
    base_env: EnvironmentSnapshot | None,
    target_env: EnvironmentSnapshot | None,
    revalidated_deps: set[str],
    dep_versions: Mapping[str, str],
) -> EnvironmentSnapshot | None:
    """Build a checkpoint environment that only updates explicitly revalidated dependencies."""
    if base_env is None and target_env is None:
        return None
    resources: dict[str, EnvResource] = {}
    if base_env is not None:
        resources.update(base_env.resources)
    for dep in revalidated_deps:
        if dep in dep_versions:
            resources[dep] = EnvResource(name=dep, version=str(dep_versions[dep]))
        elif target_env is not None and dep in target_env.resources:
            resources[dep] = target_env.resources[dep]
        elif dep in resources:
            resources[dep] = EnvResource(name=dep, version=resources[dep].version)
    return capture(run_id, (), extra=resources)


def _find_action_target(ledger: ActionLedger, target: str) -> tuple[str | None, Action | None]:
    folded = ledger.folded()
    if target in folded:
        return target, folded[target]
    for key, action in folded.items():
        if action.action_id == target:
            return key, action
    return None, None


def simulate_recovery(
    storage: Storage,
    run_id: str,
    *,
    plan: RepairPlan | None = None,
    plan_overrides: Mapping[str, Any] | None = None,
    current_environment: EnvironmentSnapshot | None = None,
    expected_model: str | None = None,
    strict_unknown: bool = True,
) -> SimulationOutcome:
    """Simulate executing ``plan`` (or ``assess(run_id).plan``) in a pure sandbox."""
    storage.get_run(run_id)
    engine = RecoveryEngine(storage, strict_unknown=strict_unknown)
    pre_decision = engine.assess(
        run_id,
        current_environment=current_environment,
        expected_model=expected_model,
    )
    active_plan = plan if plan is not None else pre_decision.plan
    overrides = dict(plan_overrides or {})
    action_outcomes = dict(overrides.get("action_outcomes") or overrides.get("outcomes") or {})
    dep_versions: dict[str, str] = {
        str(k): str(v) for k, v in (overrides.get("dependency_versions") or {}).items()
    }
    if current_environment is not None:
        for res_name, res in current_environment.resources.items():
            if res.version is not None and res_name not in dep_versions:
                dep_versions[res_name] = res.version

    # If the plan includes REPLAN_EXCLUDING for a repeating step from RISK_OBSERVED,
    # record which risk events were addressed so the replanned sandbox evaluates cleanly.
    replan_targets = {
        step.target for step in active_plan.steps if step.kind is RepairKind.REPLAN_EXCLUDING
    }
    drop_risk_ids: set[str] = set()
    if replan_targets:
        for ev in storage.read_all_events(run_id):
            if ev.type is EventType.RISK_OBSERVED and isinstance(ev.payload, Mapping):
                ev_step = ev.payload.get("repeating_step") or ev.payload.get("step")
                if not ev_step or str(ev_step) in replan_targets:
                    drop_risk_ids.add(ev.event_id)

    current_state = pre_decision.restored.state
    sandbox = _clone_run_to_sandbox(storage, run_id, drop_event_ids=drop_risk_ids)
    try:
        ledger = ActionLedger(sandbox, run_id)
        step_results: list[SimulatedStepResult] = []
        revalidated_deps: set[str] = set()
        revalidated_model = False
        reconciled_files = False
        needs_checkpoint = False
        effective_model = (
            str(overrides["model"]) if overrides.get("model") is not None else expected_model
        )

        for step in active_plan.steps:
            added: list[str] = []
            if step.kind is RepairKind.RECONCILE_ACTION:
                key, _ = _find_action_target(ledger, step.target)
                if key is None:
                    step_results.append(
                        SimulatedStepResult(
                            kind=step.kind.value,
                            target=step.target,
                            applied=False,
                            detail=f"action {step.target!r} not found in ledger",
                        )
                    )
                    continue
                raw_outcome = action_outcomes.get(step.target, action_outcomes.get(key, True))
                occurred = (
                    bool(raw_outcome.get("occurred", True))
                    if isinstance(raw_outcome, Mapping)
                    else bool(raw_outcome)
                )
                ext_id = (
                    raw_outcome.get("external_id") if isinstance(raw_outcome, Mapping) else None
                )
                settled = ledger.reconcile(
                    key,
                    occurred=occurred,
                    external_id=ext_id,
                    note="simulated reconcile",
                    reviewer="simulator",
                )
                added.append(EventType.ACTION_RECONCILED.value)
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"settled as {settled.status.value} (occurred={occurred})",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.HUMAN_REVIEW:
                key, action = _find_action_target(ledger, step.target)
                if key is not None and action is not None:
                    ledger.reconcile(
                        key,
                        occurred=True,
                        note="simulated human review approval",
                        reviewer="simulator",
                    )
                    added.append(EventType.ACTION_RECONCILED.value)
                sandbox.append_event(
                    run_id,
                    EventType.REVIEW_CONFIRMED,
                    {"components": ["goal", "progress"], "simulated": True, "target": step.target},
                    source=Origin.HUMAN,
                )
                added.append(EventType.REVIEW_CONFIRMED.value)
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail="simulated human review confirmation",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REVALIDATE_DEPENDENCY:
                dep = step.target
                revalidated_deps.add(dep)
                new_ver = dep_versions.get(dep, "revalidated")
                dep_versions.setdefault(dep, new_ver)
                sandbox.append_event(
                    run_id,
                    EventType.DEPENDENCY_DECLARED,
                    {"resource": dep, "version": new_ver, "kind": "resource"},
                    source=Origin.DETERMINISTIC,
                )
                added.append(EventType.DEPENDENCY_DECLARED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=dep,
                        applied=True,
                        detail=f"re-pinned dependency {dep!r} to version {new_ver!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REDERIVE_EVIDENCE:
                existing_ev = next(
                    (e for e in current_state.evidence if e.evidence_id == step.target), None
                )
                summary = (
                    f"{existing_ev.summary} (re-derived)"
                    if existing_ev and existing_ev.summary
                    else f"re-derived evidence {step.target}"
                )
                sandbox.append_event(
                    run_id,
                    EventType.EVIDENCE_ADDED,
                    {
                        "evidence_id": step.target,
                        "summary": summary,
                        "source": existing_ev.source if existing_ev else "simulator",
                    },
                    source=Origin.DETERMINISTIC,
                )
                added.append(EventType.EVIDENCE_ADDED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"re-derived evidence {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REDERIVE_FINDING:
                existing_f = next(
                    (f for f in current_state.findings if f.finding_id == step.target), None
                )
                claim = existing_f.claim if existing_f else f"re-derived finding {step.target}"
                sandbox.append_event(
                    run_id,
                    EventType.FINDING_ADDED,
                    {
                        "finding_id": step.target,
                        "claim": claim,
                        "evidence": list(existing_f.evidence) if existing_f else [],
                        "confidence": existing_f.confidence if existing_f else 1.0,
                    },
                    source=Origin.DETERMINISTIC,
                )
                added.append(EventType.FINDING_ADDED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"re-derived finding {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REVIEW_DECISION:
                existing_d = next(
                    (d for d in current_state.decisions if d.decision_id == step.target), None
                )
                sandbox.append_event(
                    run_id,
                    EventType.DECISION_CREATED,
                    {
                        "decision_id": step.target,
                        "decision": existing_d.decision
                        if existing_d
                        else f"reviewed {step.target}",
                        "reason": "simulated decision review",
                        "evidence": list(existing_d.evidence) if existing_d else [],
                    },
                    source=Origin.HUMAN,
                )
                added.append(EventType.DECISION_CREATED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"re-confirmed decision {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.RENEW_APPROVAL:
                sandbox.append_event(
                    run_id,
                    EventType.APPROVAL_GRANTED,
                    {
                        "approval_id": step.target,
                        "subject": step.reason or step.target,
                        "granted_by": "simulator",
                        "reason": "simulated approval renewal",
                    },
                    source=Origin.HUMAN,
                )
                added.append(EventType.APPROVAL_GRANTED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"renewed approval {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REVALIDATE_MODEL_STATE:
                revalidated_model = True
                target_model = effective_model or (
                    current_state.model.model if current_state.model else None
                )
                sandbox.append_event(
                    run_id,
                    EventType.MODEL_CHANGED,
                    {"model": target_model, "provider": "simulator"},
                    source=Origin.DETERMINISTIC,
                )
                added.append(EventType.MODEL_CHANGED.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"revalidated model state for {target_model!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.RECONCILE_FILE:
                reconciled_files = True
                sandbox.append_event(
                    run_id,
                    EventType.REASONING_SUMMARY,
                    {
                        "summary": {
                            "plan_stack": [],
                            "decisions": [],
                            "open_questions": [],
                            "working_set": [step.target],
                            "note": f"simulated file reconciliation for {step.target}",
                        }
                    },
                    source=Origin.HUMAN,
                )
                added.append(EventType.REASONING_SUMMARY.value)
                needs_checkpoint = True
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"simulated file reconciliation for {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REPLAN_EXCLUDING:
                surviving = [
                    (
                        {
                            "id": p.step_id,
                            "title": p.description,
                            "status": "blocked",
                            "depends_on": list(p.depends_on),
                        }
                        if p.step_id == step.target
                        else {
                            "id": p.step_id,
                            "title": p.description,
                            "status": p.status.value,
                            "depends_on": list(p.depends_on),
                        }
                    )
                    for p in current_state.plan
                ]
                if not any(u["id"] == step.target for u in surviving):
                    surviving.append(
                        {
                            "id": "replanned_step",
                            "title": f"Continue excluding {step.target}",
                            "status": "pending",
                            "depends_on": [],
                        }
                    )
                sandbox.append_event(
                    run_id,
                    EventType.PLAN_UPSERT,
                    {"plan_id": "simulated_replan", "units": surviving},
                    source=Origin.DETERMINISTIC,
                )
                added.append(EventType.PLAN_UPSERT.value)
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=True,
                        detail=f"replanned excluding {step.target!r}",
                        events_added=tuple(added),
                    )
                )

            elif step.kind is RepairKind.REPAIR_LOG:
                step_results.append(
                    SimulatedStepResult(
                        kind=step.kind.value,
                        target=step.target,
                        applied=False,
                        detail="corrupted event log entry cannot be repaired automatically by simulation",
                    )
                )

        # Project simulated history through the full semantic projector.
        sim_events = sandbox.read_all_events(run_id)
        simulated_state = project(run_id, sim_events, on_unprojectable="degrade")

        # Update sandbox checkpoint only for validated/repaired dimensions so
        # remaining un-repaired drift still blocks resume honestly.
        base_cp = pre_decision.restored.checkpoint
        base_cp_env = base_cp.environment if base_cp is not None else None
        sim_cp_env = _copy_environment_with_overrides(
            run_id,
            base_cp_env,
            current_environment,
            revalidated_deps,
            dep_versions,
        )
        if needs_checkpoint and simulated_state.status.value != "invalid":
            _seal_sandbox_checkpoint(
                sandbox,
                run_id,
                simulated_state,
                environment=sim_cp_env,
                reason="simulated_repair",
            )
        elif reconciled_files and simulated_state.status.value != "invalid":
            _seal_sandbox_checkpoint(
                sandbox,
                run_id,
                simulated_state,
                environment=base_cp_env,
                reason="simulated_file_reconcile",
            )

        # Compute effective environment for post-repair assessment.
        post_env = current_environment
        if revalidated_deps and post_env is None and sim_cp_env is not None:
            post_env = sim_cp_env

        post_model = (
            effective_model if (revalidated_model or expected_model is None) else expected_model
        )
        # If the checkpoint stored a different model before revalidation, and the
        # plan included REVALIDATE_MODEL_STATE, capture_state above already pinned
        # the updated ModelState onto the simulated checkpoint.
        post_decision = RecoveryEngine(sandbox, strict_unknown=strict_unknown).assess(
            run_id,
            current_environment=post_env,
            expected_model=post_model,
        )
        # Re-read projected state cleanly after checkpoint version bump.
        simulated_state = post_decision.restored.state
        state_diff = diff_states(current_state, simulated_state)

        old_decision_ids = {d.decision_id for d in current_state.decisions}
        old_finding_ids = {f.finding_id for f in current_state.findings}
        old_evidence_ids = {e.evidence_id for e in current_state.evidence}

        new_decisions = tuple(
            d.decision_id
            for d in simulated_state.decisions
            if d.decision_id not in old_decision_ids
            or any(
                e.component.value == "decision" and e.component_id == d.decision_id
                for e in state_diff.entries
            )
        )
        new_findings = tuple(
            f.finding_id
            for f in simulated_state.findings
            if f.finding_id not in old_finding_ids
            or any(
                e.component.value == "finding" and e.component_id == f.finding_id
                for e in state_diff.entries
            )
        )
        new_evidence = tuple(
            ev.evidence_id
            for ev in simulated_state.evidence
            if ev.evidence_id not in old_evidence_ids
            or any(
                e.component.value == "evidence" and e.component_id == ev.evidence_id
                for e in state_diff.entries
            )
        )

        prog = simulated_state.progress
        estimated_progress: dict[str, int] = {
            "completed": prog.completed,
            "pending": prog.pending,
            "failed": prog.failed,
        }
        if prog.total is not None:
            estimated_progress["total"] = prog.total

        would_resume = post_decision.mode is RecoveryMode.RESUME
        return SimulationOutcome(
            run_id=run_id,
            pre_mode=pre_decision.mode,
            post_mode=post_decision.mode,
            would_resume=would_resume,
            safe=would_resume,
            plan=active_plan,
            step_results=tuple(step_results),
            current_state=current_state,
            simulated_state=simulated_state,
            diff=state_diff,
            post_decision=post_decision,
            new_decisions=new_decisions,
            new_findings=new_findings,
            new_evidence=new_evidence,
            remaining_uncertain_actions=post_decision.uncertain_actions,
            estimated_progress=estimated_progress,
        )
    finally:
        sandbox.close()
