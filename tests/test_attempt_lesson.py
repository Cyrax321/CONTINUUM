"""Structured attempt memory with falsification lessons (issue #313)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from continuum.events import EventType
from continuum.interchange import export_semantic_state, import_semantic_state
from continuum.models import AttemptLesson, Origin, Run
from continuum.recovery.summary import build_attempt_lesson, render_attempt_lesson
from continuum.state.semantic import project
from continuum.storage import SQLiteStorage


def _make_storage() -> SQLiteStorage:
    storage = SQLiteStorage(":memory:")
    storage.create_run(Run(run_id="run_1", goal="g"))
    storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
    return storage


def test_derivation_from_synthetic_repair_decision_yields_one_lesson() -> None:
    """Falsified from rationale, scars from uncertain actions."""
    from continuum.checkpoint.manager import RestoredRun
    from continuum.models import (
        Component,
        ComponentValidationEntry,
        RecoveryContract,
        RecoverySafety,
        StateStatus,
        StateValidationResult,
    )
    from continuum.recovery.engine import RecoveryDecision
    from continuum.recovery.planner import RepairPlan

    storage = _make_storage()
    try:
        from continuum.actions import ActionLedger

        ledger = ActionLedger(storage, "run_1")
        ledger.claim("test.action", {"x": 1}, key="k1")
        uncertain = ledger.pending()
        assert len(uncertain) == 1

        state = project("run_1", storage.read_events("run_1"))
        report = StateValidationResult(
            run_id="run_1",
            statuses=[
                ComponentValidationEntry(
                    component=Component.EXTERNAL_DEPENDENCY,
                    component_id="db",
                    status=StateStatus.STALE,
                    detail="db v1 -> v2",
                ),
            ],
            safe_to_resume=False,
            reason="db stale",
        )
        from continuum.environment.diff import EnvironmentDiff
        from continuum.state.validator import ValidationOutcome

        validation = ValidationOutcome(
            state=state, report=report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state, checkpoint=None, pending_events=0, replayed=False
        )
        decision = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=tuple(uncertain),
            rationale=("db v1 -> v2 is stale", "1 external side effect(s) have unknown outcomes"),
        )
        lesson = build_attempt_lesson(decision, uncertain_actions=uncertain)
        assert lesson.falsified == "db v1 -> v2 is stale"
        assert lesson.scar_action_ids == [uncertain[0].action_id]
        assert "db v1 -> v2" in lesson.env_delta or "db" in lesson.env_delta
        assert lesson.source_evidence
        assert lesson.next_avoid
        assert len(lesson.falsified) <= 512
        assert lesson.attempt_id
    finally:
        storage.close()


def test_lesson_is_hash_chained_and_verify_detects_tampering() -> None:
    storage = _make_storage()
    try:
        from continuum.recovery.engine import RecoveryEngine
        from continuum.recovery.summary import record_attempt_lesson

        engine = RecoveryEngine(storage)
        from continuum.environment import StaticProvider, capture

        provider = StaticProvider(db="v2")
        snap = capture("run_1", provider)
        decision = engine.assess("run_1", current_environment=snap)
        lesson = record_attempt_lesson(
            storage, "run_1", decision, uncertain_actions=decision.uncertain_actions
        )
        assert lesson.falsified

        report = storage.verify_events("run_1")
        assert report.ok
        assert report.trusted_through["run_1"] == storage.last_sequence("run_1")

        events = list(storage.read_events("run_1"))
        tampered = None
        for ev in events:
            if ev.type == EventType.ATTEMPT_LESSON:
                tampered = ev
                break
        assert tampered is not None
        bad = tampered.model_copy(
            update={
                "payload": {
                    "falsified": "hacked",
                    "attempt_id": "x",
                    "created_at": tampered.payload.get("created_at", ""),
                }
            }
        )
        from continuum.events import AppendOnlyViolation, EventLog

        log = EventLog()
        try:
            for e in events:
                if e.event_id == tampered.event_id:
                    log.extend([bad])
                else:
                    log.extend([e])
            rep = log.verify("run_1")
            assert not rep.ok
            assert any(v.kind == "TAMPERED_CONTENT" for v in rep.violations)
        except AppendOnlyViolation as exc:
            assert "hash does not match content" in str(exc).lower()
    finally:
        storage.close()


def test_project_with_no_lesson_events_yields_empty() -> None:
    storage = _make_storage()
    try:
        state = project("run_1", storage.read_events("run_1"))
        assert state.attempt_lessons == []
        assert hasattr(state, "attempt_lessons")
    finally:
        storage.close()


def test_interchange_round_trip_preserves_lessons() -> None:
    storage = _make_storage()
    try:
        from continuum.checkpoint.manager import RestoredRun
        from continuum.environment.diff import EnvironmentDiff
        from continuum.models import (
            Component,
            ComponentValidationEntry,
            RecoveryContract,
            RecoverySafety,
            StateStatus,
            StateValidationResult,
        )
        from continuum.recovery.engine import RecoveryDecision
        from continuum.recovery.planner import RepairPlan
        from continuum.recovery.summary import record_attempt_lesson
        from continuum.state.validator import ValidationOutcome

        state_before = project("run_1", storage.read_events("run_1"))
        report = StateValidationResult(
            run_id="run_1",
            statuses=[
                ComponentValidationEntry(
                    component=Component.GOAL, status=StateStatus.STALE, detail="goal stale"
                )
            ],
            safe_to_resume=False,
            reason="goal stale",
        )
        validation = ValidationOutcome(
            state=state_before, report=report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state_before, checkpoint=None, pending_events=0, replayed=False
        )
        decision = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=(),
            rationale=("goal stale",),
        )
        lesson = record_attempt_lesson(storage, "run_1", decision)
        state_after = project("run_1", storage.read_events("run_1"))
        assert len(state_after.attempt_lessons) == 1
        payload = export_semantic_state(state_after)
        imported = import_semantic_state(payload)
        assert imported.attempt_lessons == state_after.attempt_lessons
        assert imported.attempt_lessons[0].falsified == lesson.falsified
    finally:
        storage.close()


def test_lesson_survives_compaction() -> None:
    storage = SQLiteStorage(":memory:")
    try:
        storage.create_run(Run(run_id="run_1", goal="g"))
        storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
        from continuum.checkpoint.manager import CheckpointManager

        manager = CheckpointManager(storage)
        manager.checkpoint("run_1")
        from continuum.checkpoint.manager import RestoredRun
        from continuum.environment.diff import EnvironmentDiff
        from continuum.models import (
            Component,
            ComponentValidationEntry,
            RecoveryContract,
            RecoverySafety,
            StateStatus,
            StateValidationResult,
        )
        from continuum.recovery.engine import RecoveryDecision
        from continuum.recovery.planner import RepairPlan
        from continuum.recovery.summary import record_attempt_lesson
        from continuum.state.validator import ValidationOutcome

        state = project("run_1", storage.read_events("run_1"))
        report = StateValidationResult(
            run_id="run_1",
            statuses=[
                ComponentValidationEntry(
                    component=Component.EXTERNAL_DEPENDENCY,
                    status=StateStatus.STALE,
                    detail="dep stale",
                )
            ],
            safe_to_resume=False,
            reason="dep stale",
        )
        validation = ValidationOutcome(
            state=state, report=report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state, checkpoint=None, pending_events=0, replayed=False
        )
        decision = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=(),
            rationale=("dep stale",),
        )
        lesson = record_attempt_lesson(storage, "run_1", decision)
        assert storage.supports_compaction
        report2 = storage.compact_run("run_1")
        assert report2["archived"] >= 0
        all_events = list(storage.read_archived_events("run_1")) + list(
            storage.read_events("run_1")
        )
        state2 = project("run_1", all_events)
        assert any(
            lesson.attempt_id == lesson_item.attempt_id for lesson_item in state2.attempt_lessons
        )
        restored2 = manager.restore("run_1")
        assert any(
            lesson.attempt_id == lesson_item.attempt_id
            for lesson_item in restored2.state.attempt_lessons
        )
    finally:
        storage.close()


def test_lesson_size_bounded() -> None:
    from continuum.checkpoint.manager import RestoredRun
    from continuum.environment.diff import EnvironmentDiff
    from continuum.models import (
        Component,
        ComponentValidationEntry,
        RecoveryContract,
        RecoverySafety,
        StateStatus,
        StateValidationResult,
    )
    from continuum.recovery.engine import RecoveryDecision
    from continuum.recovery.planner import RepairPlan
    from continuum.recovery.summary import build_attempt_lesson
    from continuum.state.validator import ValidationOutcome

    storage = _make_storage()
    try:
        state = project("run_1", storage.read_events("run_1"))
        oversize = "x" * 1000
        report = StateValidationResult(
            run_id="run_1",
            statuses=[
                ComponentValidationEntry(
                    component=Component.GOAL, status=StateStatus.STALE, detail=oversize
                )
            ],
            safe_to_resume=False,
            reason=oversize,
        )
        validation = ValidationOutcome(
            state=state, report=report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state, checkpoint=None, pending_events=0, replayed=False
        )
        decision = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=(),
            rationale=(oversize, oversize),
        )
        lesson = build_attempt_lesson(decision)
        assert len(lesson.falsified) <= 512
        assert len(lesson.env_delta) <= 512
        assert len(lesson.next_avoid) <= 512
        for ev in lesson.source_evidence:
            assert len(ev) <= 512
        total = len(json.dumps(lesson.model_dump(mode="json"), sort_keys=True).encode())
        assert total <= 2048
    finally:
        storage.close()


def test_briefing_includes_lessons_and_excludes_raw_tail(tmp_path=None) -> None:
    from continuum.state.semantic import project

    storage = SQLiteStorage(":memory:")
    try:
        storage.create_run(Run(run_id="run_1", goal="g"))
        storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
        from continuum.checkpoint.manager import RestoredRun
        from continuum.environment.diff import EnvironmentDiff
        from continuum.models import (
            Component,
            ComponentValidationEntry,
            RecoveryContract,
            RecoverySafety,
            StateStatus,
            StateValidationResult,
        )
        from continuum.recovery.engine import RecoveryDecision
        from continuum.recovery.planner import RepairPlan
        from continuum.recovery.summary import record_attempt_lesson
        from continuum.state.validator import ValidationOutcome

        state = project("run_1", storage.read_events("run_1"))
        report = StateValidationResult(
            run_id="run_1",
            statuses=[
                ComponentValidationEntry(
                    component=Component.GOAL, status=StateStatus.STALE, detail="goal stale"
                )
            ],
            safe_to_resume=False,
            reason="goal stale",
        )
        validation = ValidationOutcome(
            state=state, report=report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state, checkpoint=None, pending_events=0, replayed=False
        )
        decision = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=(),
            rationale=("goal stale",),
        )
        lesson = record_attempt_lesson(storage, "run_1", decision)
        storage.append_event(
            "run_1",
            EventType.EVIDENCE_ADDED,
            {
                "evidence_id": "tail_1",
                "summary": "Traceback: raw error tail that should be excluded",
                "status": "valid",
            },
        )
        state2 = project("run_1", storage.read_events("run_1"))
        assert any(
            lesson_item.attempt_id == lesson.attempt_id for lesson_item in state2.attempt_lessons
        )
        from continuum.recovery.engine import RecoveryEngine

        decision2 = RecoveryEngine(storage).assess("run_1")
        assert decision2.state.attempt_lessons
        from continuum.recovery.summary import render_attempt_lesson

        lines = render_attempt_lesson(decision2.state.attempt_lessons[0])
        assert any("falsified" in line or lesson.falsified[:20] in line for line in lines)
        for line in lines:
            assert "Traceback" not in line
    finally:
        storage.close()


def test_property_ordering_deterministic_by_created_at() -> None:

    storage = SQLiteStorage(":memory:")
    try:
        storage.create_run(Run(run_id="run_1", goal="g"))
        storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
        base_time = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        lessons = [
            AttemptLesson(
                attempt_id="a2", falsified="second", created_at=base_time + timedelta(seconds=10)
            ),
            AttemptLesson(attempt_id="a1", falsified="first", created_at=base_time),
            AttemptLesson(
                attempt_id="a3", falsified="third", created_at=base_time + timedelta(seconds=20)
            ),
        ]
        for lesson in lessons:
            storage.append_event(
                "run_1",
                EventType.ATTEMPT_LESSON,
                lesson.model_dump(mode="json"),
                source=Origin.DETERMINISTIC,
            )
        state = project("run_1", storage.read_events("run_1"))
        ids = [lesson.attempt_id for lesson in state.attempt_lessons]
        assert ids == ["a1", "a2", "a3"]
        state2 = project("run_1", storage.read_events("run_1"))
        assert [lesson_item.attempt_id for lesson_item in state2.attempt_lessons] == ids
        dup = AttemptLesson(
            attempt_id="a1", falsified="duplicate", created_at=base_time + timedelta(seconds=30)
        )
        storage.append_event(
            "run_1",
            EventType.ATTEMPT_LESSON,
            dup.model_dump(mode="json"),
            source=Origin.DETERMINISTIC,
        )
        state3 = project("run_1", storage.read_events("run_1"))
        a1 = next(
            lesson_item for lesson_item in state3.attempt_lessons if lesson_item.attempt_id == "a1"
        )
        assert a1.falsified == "first"
    finally:
        storage.close()


def test_build_attempt_lesson_adaptive_truncation_under_size_budget() -> None:
    """Adaptive truncation progressively trims fields and evidence under 2048 bytes."""
    from continuum.checkpoint.manager import RestoredRun
    from continuum.environment.diff import EnvironmentDiff
    from continuum.models import (
        Component,
        ComponentValidationEntry,
        RecoveryContract,
        RecoverySafety,
        StateStatus,
        StateValidationResult,
    )
    from continuum.recovery.engine import RecoveryDecision
    from continuum.recovery.planner import RepairPlan
    from continuum.state.validator import ValidationOutcome

    storage = _make_storage()
    try:
        state = project("run_1", storage.read_events("run_1"))

        # Case 1: Field-level halving brings total bytes under 2048 bytes
        single_status = [
            ComponentValidationEntry(
                component=Component.EXTERNAL_DEPENDENCY,
                component_id=f"dep_{i}",
                status=StateStatus.STALE,
                detail="x" * 512,
            )
            for i in range(2)
        ]
        single_report = StateValidationResult(
            run_id="run_1",
            statuses=single_status,
            safe_to_resume=False,
            reason="y" * 512,
        )
        single_validation = ValidationOutcome(
            state=state, report=single_report, environment_diff=EnvironmentDiff()
        )
        contract = RecoveryContract(
            run_id="run_1",
            checkpoint_version=0,
            recovery_status=RecoverySafety.REQUIRES_REPAIR,
            verified=[],
            invalidated=[],
            required_actions=[],
        )
        restored = RestoredRun(
            run_id="run_1", state=state, checkpoint=None, pending_events=0, replayed=False
        )
        decision_single = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=single_validation,
            restored=restored,
            uncertain_actions=(),
            rationale=("z" * 512,),
        )
        lesson_single = build_attempt_lesson(decision_single)
        total_single = len(
            json.dumps(lesson_single.model_dump(mode="json"), sort_keys=True).encode()
        )
        assert total_single <= 2048
        assert len(lesson_single.falsified) < 512

        # Case 2: 8 entries with 512-byte details creates >4KB of raw evidence and fields
        statuses = [
            ComponentValidationEntry(
                component=Component.EXTERNAL_DEPENDENCY,
                component_id=f"dep_{i}",
                status=StateStatus.STALE,
                detail="x" * 512,
            )
            for i in range(8)
        ]
        report = StateValidationResult(
            run_id="run_1",
            statuses=statuses,
            safe_to_resume=False,
            reason="stale dependency failure",
        )
        validation = ValidationOutcome(
            state=state, report=report, environment_diff=EnvironmentDiff()
        )
        decision_multi = RecoveryDecision(
            run_id="run_1",
            mode="repair_and_resume",  # type: ignore[arg-type]
            contract=contract,
            plan=RepairPlan(steps=[]),
            validation=validation,
            restored=restored,
            uncertain_actions=(),
            rationale=("y" * 512,),
        )
        lesson_multi = build_attempt_lesson(decision_multi)
        total_multi = len(json.dumps(lesson_multi.model_dump(mode="json"), sort_keys=True).encode())
        assert total_multi <= 2048
        # Adaptive loop reduced evidence list from 8 items down to fit within the cap
        assert len(lesson_multi.source_evidence) < 8
    finally:
        storage.close()


def test_render_attempt_lesson_dict_input() -> None:
    """render_attempt_lesson handles dictionary inputs with all summary fields."""
    raw_lesson = {
        "attempt_id": "attempt_1",
        "falsified": "cache invalidated by external service",
        "env_delta": "redis port changed from 6379 to 6380",
        "scar_action_ids": ["act_flush", "act_sync"],
        "next_avoid": "avoid blind cache eviction without ping",
        "source_evidence": ["log line 1", "log line 2", "log line 3", "log line 4"],
    }
    lines = render_attempt_lesson(raw_lesson)
    assert lines[0] == "attempt attempt_1: cache invalidated by external service"
    assert lines[1] == "env delta: redis port changed from 6379 to 6380"
    assert lines[2] == "scar actions: act_flush, act_sync"
    assert lines[3] == "next avoid: avoid blind cache eviction without ping"
    assert lines[4] == "evidence: log line 1"
    assert lines[5] == "evidence: log line 2"
    assert lines[6] == "evidence: log line 3"
    assert len(lines) == 7


def test_render_attempt_lesson_empty_attempt_id_with_falsified() -> None:
    """render_attempt_lesson formats falsified message when attempt_id is empty."""
    dict_lesson = {
        "attempt_id": "",
        "falsified": "hypothesis refuted",
    }
    lines = render_attempt_lesson(dict_lesson)
    assert lines == ["falsified: hypothesis refuted"]

    # When both attempt_id and falsified are empty, skips both lines
    delta_only = {
        "attempt_id": "",
        "falsified": "",
        "env_delta": "network timeout",
    }
    delta_lines = render_attempt_lesson(delta_only)
    assert delta_lines == ["env delta: network timeout"]

    # When attempt_id is set but falsified is empty
    id_only = {
        "attempt_id": "attempt_42",
        "falsified": "",
    }
    id_lines = render_attempt_lesson(id_only)
    assert id_lines == ["attempt attempt_42"]


def test_build_attempt_lesson_shrinks_oversized_scars_within_2048_bytes() -> None:
    """The adaptive shrink loop must trim scar_action_ids to remain within 2048 bytes (#1966)."""
    import signal
    from types import SimpleNamespace

    from continuum.models import (
        Action,
        Component,
        ComponentValidationEntry,
        StateStatus,
        StateValidationResult,
    )
    from continuum.recovery.summary import _lesson_total_bytes

    report = StateValidationResult(
        run_id="run_1",
        statuses=[
            ComponentValidationEntry(
                component=Component.EXTERNAL_DEPENDENCY,
                component_id="dep_1",
                status=StateStatus.STALE,
                detail="e" * 900,
            ),
            ComponentValidationEntry(
                component=Component.GOAL,
                component_id=None,
                status=StateStatus.STALE,
                detail="a" * 900,
            ),
        ],
        safe_to_resume=False,
        reason="goal went stale",
    )
    decision = SimpleNamespace(
        run_id="run_1",
        rationale=("the goal was not achieved",),
        validation=SimpleNamespace(report=report),
        restored=None,
        uncertain_actions=[
            Action(run_id="run_1", action_type="shell", action_id="s" * 200) for _ in range(16)
        ],
    )

    # Guard against the infinite-loop hang on unpatched shrink logic (Unix).
    has_alarm = hasattr(signal, "SIGALRM")
    if has_alarm:

        def _timeout_handler(signum: int, frame: object) -> None:
            raise TimeoutError("build_attempt_lesson hung in shrink loop")

        prev_handler = signal.signal(signal.SIGALRM, _timeout_handler)
        signal.alarm(3)
    try:
        lesson = build_attempt_lesson(decision)
    finally:
        if has_alarm:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, prev_handler)

    assert _lesson_total_bytes(lesson) <= 2048

    # Case without validation / evidence: oversized scars alone must be trimmed.
    decision_no_val = SimpleNamespace(
        run_id="run_1",
        rationale=("the goal was not achieved",),
        validation=None,
        restored=None,
        uncertain_actions=[
            Action(run_id="run_1", action_type="shell", action_id="s" * 200) for _ in range(16)
        ],
    )
    lesson_no_val = build_attempt_lesson(decision_no_val)
    assert _lesson_total_bytes(lesson_no_val) <= 2048

    # Single oversized scar item must shrink all the way down if needed.
    decision_single_scar = SimpleNamespace(
        run_id="run_1",
        rationale=("r" * 400,),
        validation=None,
        restored=None,
        uncertain_actions=[Action(run_id="run_1", action_type="shell", action_id="x" * 2500)],
    )
    lesson_single_scar = build_attempt_lesson(decision_single_scar)
    assert _lesson_total_bytes(lesson_single_scar) <= 2048
    assert all(len(s) <= 512 for s in lesson_single_scar.scar_action_ids)
