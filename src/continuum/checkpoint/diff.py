"""Semantic checkpoint diffing and rewind-impact preview (issue #2169).

Reuses :func:`continuum.state.diff.diff_states`,
:func:`continuum.checkpoint.rewind.resolve_checkpoint`, and
:class:`continuum.recovery.engine.RecoveryEngine` in read-only mode so operators
can inspect semantic state changes, checkpoint metadata, and projected next
resume verdicts before committing a destructive ``rewind``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from continuum.checkpoint.rewind import resolve_checkpoint
from continuum.events import Event, EventType, IntegrityReport
from continuum.models import Origin, Run, SemanticState, StateCheckpoint, StateDiff
from continuum.recovery.engine import RecoveryDecision, RecoveryEngine
from continuum.recovery.gate import EditPreconditionError, check_preconditions
from continuum.state.diff import diff_states, render_diff
from continuum.state.semantic import project
from continuum.storage.base import RunNotFound, Storage

__all__ = [
    "CheckpointDiff",
    "CheckpointMetadataSnapshot",
    "RewindImpact",
    "compare_checkpoints",
    "render_checkpoint_diff",
]


@dataclass(frozen=True, slots=True)
class CheckpointMetadataSnapshot:
    """Metadata summary for one side of a checkpoint comparison."""

    checkpoint_id: str | None
    version: int
    source_sequence: int
    trigger: str
    integrity_hash: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot metadata to JSON-native primitives."""
        return {
            "checkpoint_id": self.checkpoint_id,
            "version": self.version,
            "source_sequence": self.source_sequence,
            "trigger": self.trigger,
            "integrity_hash": self.integrity_hash,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class RewindImpact:
    """Projected recovery verdict delta if the run were rewound to the target checkpoint."""

    target_checkpoint_id: str
    target_sequence: int
    current_mode: str
    projected_mode: str
    current_safe: bool
    projected_safe: bool
    mode_changed: bool
    cleared_uncertain_actions: tuple[str, ...]
    current_repair_plan: tuple[dict[str, Any], ...]
    projected_repair_plan: tuple[dict[str, Any], ...]
    repair_plan_changed: bool
    rewind_allowed: bool
    precondition_blockers: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize rewind impact summary to JSON-native primitives."""
        return {
            "target_checkpoint_id": self.target_checkpoint_id,
            "target_sequence": self.target_sequence,
            "current_mode": self.current_mode,
            "projected_mode": self.projected_mode,
            "current_safe": self.current_safe,
            "projected_safe": self.projected_safe,
            "mode_changed": self.mode_changed,
            "cleared_uncertain_actions": list(self.cleared_uncertain_actions),
            "current_repair_plan": list(self.current_repair_plan),
            "projected_repair_plan": list(self.projected_repair_plan),
            "repair_plan_changed": self.repair_plan_changed,
            "rewind_allowed": self.rewind_allowed,
            "precondition_blockers": list(self.precondition_blockers),
        }


@dataclass(frozen=True, slots=True)
class CheckpointDiff:
    """Combined metadata, semantic state diff, and rewind impact between checkpoints."""

    run_id: str
    before: CheckpointMetadataSnapshot
    after: CheckpointMetadataSnapshot
    semantic_diff: StateDiff
    rewind_impact: RewindImpact

    def to_dict(self) -> dict[str, Any]:
        """Serialize the complete checkpoint comparison to JSON-native primitives."""
        return {
            "run_id": self.run_id,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "semantic_diff": self.semantic_diff.model_dump(mode="json"),
            "rewind_impact": self.rewind_impact.to_dict(),
        }


class _RewindPreviewStorageView(Storage):
    """Read-only Storage wrapper projecting history capped at a target checkpoint."""

    def __init__(self, inner: Storage, run_id: str, target_cp: StateCheckpoint) -> None:
        self._inner = inner
        self._run_id = run_id
        self._target_cp = target_cp
        self._target_seq = target_cp.state.source_sequence

    def _bound_upto(self, upto: int | None) -> int:
        if upto is None:
            return self._target_seq
        return min(upto, self._target_seq)

    def close(self) -> None:
        return None

    def create_run(self, run: Run) -> Run:
        raise NotImplementedError

    def create_run_started(self, run: Run, *, source: Origin = Origin.DETERMINISTIC) -> Run:
        raise NotImplementedError

    def get_run(self, run_id: str) -> Run:
        if run_id != self._run_id:
            raise RunNotFound(run_id)
        return self._inner.get_run(run_id)

    def update_run(self, run: Run) -> Run:
        raise NotImplementedError

    def list_runs(self, *, limit: int | None = None) -> Sequence[Run]:
        del limit
        return (self.get_run(self._run_id),)

    def get_active_run(self) -> Run | None:
        return self.get_run(self._run_id)

    def append_event(
        self,
        run_id: str,
        type: EventType,
        payload: Mapping[str, Any] | None = None,
        *,
        causer_event_id: str | None = None,
        expected_sequence: int | None = None,
        source: Origin = Origin.DETERMINISTIC,
    ) -> Event:
        raise NotImplementedError

    def read_archived_events(
        self,
        run_id: str,
        *,
        upto: int | None = None,
        rehydrate: bool = True,
    ) -> Sequence[Event]:
        return self._inner.read_archived_events(
            run_id, upto=self._bound_upto(upto), rehydrate=rehydrate
        )

    def read_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        upto: int | None = None,
        rehydrate: bool = True,
    ) -> Sequence[Event]:
        return self._inner.read_events(
            run_id,
            after_sequence=after_sequence,
            upto=self._bound_upto(upto),
            rehydrate=rehydrate,
        )

    def last_sequence(self, run_id: str) -> int:
        return min(self._inner.last_sequence(run_id), self._target_seq)

    def verify_events(self, run_id: str, *, deep: bool = False) -> IntegrityReport:
        return self._inner.verify_events(run_id, deep=deep)

    def put_version(self, state: SemanticState, *, reason: str = "", force: bool = False) -> int:
        raise NotImplementedError

    def get_version(self, run_id: str, version: int) -> SemanticState:
        return self._inner.get_version(run_id, version)

    def latest_version(self, run_id: str) -> SemanticState | None:
        if run_id != self._run_id:
            return None
        return self._target_cp.state

    def list_versions(self, run_id: str) -> Sequence[int]:
        return [v for v in self._inner.list_versions(run_id) if v <= self._target_cp.version]

    def put_checkpoint(self, checkpoint: StateCheckpoint) -> StateCheckpoint:
        raise NotImplementedError

    def get_checkpoint(self, checkpoint_id: str) -> StateCheckpoint:
        return self._inner.get_checkpoint(checkpoint_id)

    def latest_checkpoint(self, run_id: str) -> StateCheckpoint | None:
        cps = self.list_checkpoints(run_id)
        return cps[-1] if cps else None

    def list_checkpoints(self, run_id: str) -> Sequence[StateCheckpoint]:
        return [
            cp
            for cp in self._inner.list_checkpoints(run_id)
            if cp.state.source_sequence <= self._target_seq
        ]

    def delete_checkpoint(self, checkpoint_id: str) -> None:
        raise NotImplementedError

    def append_sealed(self, event: Event) -> Event:
        raise NotImplementedError


def _snapshot_from_cp(cp: StateCheckpoint) -> CheckpointMetadataSnapshot:
    trigger = cp.trigger.value if hasattr(cp.trigger, "value") else str(cp.trigger)
    return CheckpointMetadataSnapshot(
        checkpoint_id=cp.checkpoint_id,
        version=cp.version,
        source_sequence=cp.state.source_sequence,
        trigger=trigger,
        integrity_hash=cp.integrity_hash or "",
        created_at=cp.created_at.isoformat(),
    )


def _plan_entries(decision: RecoveryDecision) -> tuple[dict[str, Any], ...]:
    return tuple(
        {"kind": step.kind.value, "target": step.target, "reason": step.reason}
        for step in decision.plan.steps
    )


def _blocker_descriptions(rationale: Mapping[str, Any]) -> tuple[str, ...]:
    items: list[str] = []
    for auth in rationale.get("unsettled_authorizations", []) or []:
        items.append(
            f"unsettled authorization {auth.get('approval_id', '?')} at seq {auth.get('sequence', '?')}"
        )
    for dep in rationale.get("depended_results", []) or []:
        items.append(
            f"depended result {dep.get('action_id', '?')} ({dep.get('key', '?')}) at seq {dep.get('sequence', '?')}"
        )
    for slot in rationale.get("uncertain_slots", []) or []:
        items.append(
            f"uncertain slot {slot.get('action_id', '?')} ({slot.get('status', '?')}) at seq {slot.get('sequence', '?')}"
        )
    return tuple(items)


def _compute_rewind_impact(
    storage: Storage, run_id: str, target_cp: StateCheckpoint
) -> RewindImpact:
    current_decision = RecoveryEngine(storage).assess(run_id)
    preview_store = _RewindPreviewStorageView(storage, run_id, target_cp)
    projected_decision = RecoveryEngine(preview_store).assess(
        run_id,
        current_environment=target_cp.environment,
    )

    projected_uncertain_ids = {a.action_id for a in projected_decision.uncertain_actions}
    cleared = tuple(
        sorted(
            f"{a.action_id} ({a.action_type}, {a.status.value})"
            for a in current_decision.uncertain_actions
            if a.action_id not in projected_uncertain_ids
        )
    )
    current_plan = _plan_entries(current_decision)
    projected_plan = _plan_entries(projected_decision)

    rewind_allowed = True
    blockers: tuple[str, ...] = ()
    try:
        check_preconditions(
            storage,
            run_id,
            target_cp.state.source_sequence,
            edit_type="restore",
        )
    except EditPreconditionError as exc:
        rewind_allowed = False
        blockers = _blocker_descriptions(exc.rationale)

    return RewindImpact(
        target_checkpoint_id=target_cp.checkpoint_id,
        target_sequence=target_cp.state.source_sequence,
        current_mode=current_decision.mode.value,
        projected_mode=projected_decision.mode.value,
        current_safe=current_decision.safe,
        projected_safe=projected_decision.safe,
        mode_changed=current_decision.mode is not projected_decision.mode,
        cleared_uncertain_actions=cleared,
        current_repair_plan=current_plan,
        projected_repair_plan=projected_plan,
        repair_plan_changed=current_plan != projected_plan,
        rewind_allowed=rewind_allowed,
        precondition_blockers=blockers,
    )


def compare_checkpoints(
    storage: Storage,
    run_id: str,
    from_checkpoint: str,
    to_checkpoint: str | None = None,
) -> CheckpointDiff:
    """Compare two checkpoints (or one checkpoint vs live run state) semantically."""
    storage.get_run(run_id)
    before_cp = resolve_checkpoint(storage, run_id, from_checkpoint)
    before_meta = _snapshot_from_cp(before_cp)

    if to_checkpoint is not None:
        after_cp = resolve_checkpoint(storage, run_id, to_checkpoint)
        after_meta = _snapshot_from_cp(after_cp)
        after_state = after_cp.state
    else:
        events = storage.read_all_events(run_id)
        after_state = (
            project(run_id, events, on_unprojectable="degrade") if events else before_cp.state
        )
        after_meta = CheckpointMetadataSnapshot(
            checkpoint_id=None,
            version=after_state.version,
            source_sequence=after_state.source_sequence,
            trigger="live",
            integrity_hash="",
            created_at="",
        )

    semantic_diff = diff_states(before_cp.state, after_state)
    impact = _compute_rewind_impact(storage, run_id, before_cp)
    return CheckpointDiff(
        run_id=run_id,
        before=before_meta,
        after=after_meta,
        semantic_diff=semantic_diff,
        rewind_impact=impact,
    )


def render_checkpoint_diff(diff: CheckpointDiff) -> str:
    """Render checkpoint metadata, semantic diff, and rewind impact for CLI output."""
    after_label = (
        f"{diff.after.checkpoint_id} (v{diff.after.version}, seq {diff.after.source_sequence}, "
        f"trigger={diff.after.trigger})"
        if diff.after.checkpoint_id is not None
        else f"live state (seq {diff.after.source_sequence})"
    )
    lines = [
        f"Checkpoint comparison for run {diff.run_id}",
        f"  From: {diff.before.checkpoint_id} (v{diff.before.version}, seq {diff.before.source_sequence}, trigger={diff.before.trigger}, hash={diff.before.integrity_hash[:12]})",
        f"  To:   {after_label}",
        "",
        render_diff(diff.semantic_diff),
        "",
        f"Rewind impact (if rewinding to {diff.before.checkpoint_id or '<checkpoint>'}):",
        f"  Resume mode: {diff.rewind_impact.current_mode} -> {diff.rewind_impact.projected_mode}"
        f" (safe: {diff.rewind_impact.current_safe} -> {diff.rewind_impact.projected_safe})",
        f"  Precondition gate: {'ready' if diff.rewind_impact.rewind_allowed else 'blocked'}",
    ]
    if diff.rewind_impact.cleared_uncertain_actions:
        lines.append(
            f"  Cleared uncertain actions ({len(diff.rewind_impact.cleared_uncertain_actions)}): "
            + ", ".join(diff.rewind_impact.cleared_uncertain_actions)
        )
    if diff.rewind_impact.repair_plan_changed:
        lines.append(
            f"  Repair steps: {len(diff.rewind_impact.current_repair_plan)} -> {len(diff.rewind_impact.projected_repair_plan)}"
        )
    if diff.rewind_impact.precondition_blockers:
        lines.append("  Gate blockers: " + "; ".join(diff.rewind_impact.precondition_blockers))
    return "\n".join(lines)
