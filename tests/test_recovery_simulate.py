"""Tests for pure recovery repair-plan replay and simulation (issue #2175)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from continuum.actions import ActionLedger
from continuum.checkpoint import CheckpointManager
from continuum.cli import ExitCode, main
from continuum.environment import StaticProvider, capture
from continuum.events import EventType
from continuum.models import ApprovalStatus, EnvResource, Origin, RecoveryMode, Run
from continuum.recovery.planner import RepairKind, RepairPlan, RepairStep
from continuum.recovery.simulate import load_repair_plan, parse_repair_plan, simulate_recovery
from continuum.storage import SQLiteStorage


def _run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_parse_repair_plan_accepts_plan_steps_and_resume_formats() -> None:
    p1, _ = parse_repair_plan(
        {"steps": [{"kind": "reconcile_action", "target": "act_1", "requires_human": True}]}
    )
    assert len(p1.steps) == 1
    assert p1.steps[0].kind is RepairKind.RECONCILE_ACTION

    p2, overrides = parse_repair_plan(
        {
            "repairs": ["reconcile_action:act_1", "revalidate_dependency:pandas"],
            "dependency_versions": {"pandas": "2.2"},
        }
    )
    assert len(p2.steps) == 2
    assert p2.steps[1].kind is RepairKind.REVALIDATE_DEPENDENCY
    assert overrides["dependency_versions"] == {"pandas": "2.2"}

    p3, _ = parse_repair_plan([{"kind": "human_review", "target": "goal"}])
    assert p3.steps[0].kind is RepairKind.HUMAN_REVIEW


def test_simulate_from_resume_reconciles_uncertain_action_without_mutating(
    tmp_path: Path,
) -> None:
    db = str(tmp_path / "sim_action.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_act", goal="Send invoice cleanly"))
        ActionLedger(store, "run_act").claim(
            "send_invoice", {"invoice": "INV-1"}, key="invoice:INV-1"
        )
        before_seq = store.last_sequence("run_act")
        before_events = len(store.read_all_events("run_act"))

    code, out, err = _run_cli(
        "--db", db, "--json", "replay", "--run-id", "run_act", "--from-resume"
    )
    assert code == ExitCode.OK, err
    data = json.loads(out)
    assert data["simulated"] is True
    assert data["mutated_real_run"] is False
    assert data["pre_mode"] == "request_human"
    assert data["post_mode"] == "resume"
    assert data["would_resume"] is True
    assert data["remaining_uncertain_actions"] == []
    assert data["simulated_steps"][0]["kind"] == "reconcile_action"
    assert data["simulated_steps"][0]["applied"] is True

    # Real storage is completely untouched.
    with SQLiteStorage(db) as store:
        assert store.last_sequence("run_act") == before_seq
        assert len(store.read_all_events("run_act")) == before_events
        assert ActionLedger(store, "run_act").pending()


def test_incomplete_plan_reports_non_resume_and_nonzero_exit(tmp_path: Path) -> None:
    db = str(tmp_path / "sim_partial.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_p", goal="Two pending actions"))
        ledger = ActionLedger(store, "run_p")
        c1 = ledger.claim("email", {"to": "a"}, key="mail:a")
        c2 = ledger.claim("email", {"to": "b"}, key="mail:b")

    plan_file = tmp_path / "partial.json"
    plan_file.write_text(
        json.dumps({"steps": [{"kind": "reconcile_action", "target": c1.key}]}),
        encoding="utf-8",
    )

    code, out, _ = _run_cli(
        "--db", db, "--json", "replay", "--run-id", "run_p", "--plan", str(plan_file)
    )
    assert code != ExitCode.OK
    data = json.loads(out)
    assert data["would_resume"] is False
    assert data["post_mode"] == "request_human"
    assert len(data["remaining_uncertain_actions"]) == 1
    assert c2.key or data["remaining_uncertain_actions"][0]["action_type"] == "email"


def test_simulate_dependency_evidence_finding_decision_diff_and_resume(tmp_path: Path) -> None:
    db = str(tmp_path / "sim_deps.db")
    env_v1 = capture("run_d", StaticProvider({"pandas": EnvResource(name="pandas", version="2.0")}))
    env_v2 = capture("run_d", StaticProvider({"pandas": EnvResource(name="pandas", version="2.2")}))

    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_d", goal="Analyze dataset"))
        store.append_event(
            "run_d", EventType.DEPENDENCY_DECLARED, {"resource": "pandas", "version": "2.0"}
        )
        store.append_event(
            "run_d",
            EventType.EVIDENCE_ADDED,
            {"evidence_id": "ev1", "summary": "row count 100", "source": "pandas"},
        )
        store.append_event(
            "run_d",
            EventType.FINDING_ADDED,
            {"finding_id": "f1", "claim": "clean dataset", "evidence": ["ev1"]},
        )
        store.append_event(
            "run_d",
            EventType.DECISION_CREATED,
            {"decision_id": "d1", "decision": "proceed", "evidence": ["ev1"]},
        )
        CheckpointManager(store).checkpoint("run_d", environment=env_v1, reason="baseline")

        # Validate under drifted env -> should require dependency revalidation and re-derivation.
        outcome = simulate_recovery(store, "run_d", current_environment=env_v2)
        assert outcome.pre_mode in (RecoveryMode.REPAIR_AND_RESUME, RecoveryMode.REQUEST_HUMAN)
        assert outcome.post_mode is RecoveryMode.RESUME
        assert outcome.would_resume is True
        assert any(e.component.value == "external_dependency" for e in outcome.diff.entries)
        assert "f1" in outcome.new_findings or "ev1" in outcome.new_evidence

    # Also verify CLI text rendering and --from-resume --env flag
    code, text_out, _ = _run_cli(
        "--db", db, "replay", "--run-id", "run_d", "--from-resume", "--env", "pandas=2.2"
    )
    assert code == ExitCode.OK
    assert "CONTINUUM RECOVERY SIMULATION" in text_out
    assert "Would resume:    yes (safe)" in text_out
    assert "State diff:" in text_out


def test_simulate_all_remaining_repair_kinds(tmp_path: Path) -> None:
    db = str(tmp_path / "sim_all.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(
            Run(run_id="run_all", goal="Exercise all repair kinds"), source=Origin.EXTERNAL_AGENT
        )
        store.append_event(
            "run_all", EventType.APPROVAL_REQUESTED, {"approval_id": "app1", "subject": "deploy"}
        )
        store.append_event("run_all", EventType.MODEL_CHANGED, {"model": "gpt-4o"})
        store.append_event(
            "run_all",
            EventType.PLAN_UPSERT,
            {
                "plan_id": "p1",
                "units": [
                    {"id": "step_bad", "title": "bad loop", "status": "pending", "depends_on": []},
                    {
                        "id": "step_good",
                        "title": "safe path",
                        "status": "pending",
                        "depends_on": [],
                    },
                ],
            },
        )
        CheckpointManager(store).checkpoint("run_all", reason="cp1")

        full_plan = RepairPlan(
            steps=[
                RepairStep(kind=RepairKind.HUMAN_REVIEW, target="goal"),
                RepairStep(kind=RepairKind.RENEW_APPROVAL, target="app1"),
                RepairStep(kind=RepairKind.REVALIDATE_MODEL_STATE, target="gpt-4.1"),
                RepairStep(kind=RepairKind.RECONCILE_FILE, target="src/app.py"),
                RepairStep(kind=RepairKind.REPLAN_EXCLUDING, target="step_bad"),
                RepairStep(kind=RepairKind.REPAIR_LOG, target="seq_99"),
            ]
        )
        outcome = simulate_recovery(
            store,
            "run_all",
            plan=full_plan,
            plan_overrides={"model": "gpt-4.1"},
        )
        by_kind = {r.kind: r for r in outcome.step_results}
        assert by_kind[RepairKind.HUMAN_REVIEW.value].applied is True
        assert by_kind[RepairKind.RENEW_APPROVAL.value].applied is True
        assert by_kind[RepairKind.REVALIDATE_MODEL_STATE.value].applied is True
        assert by_kind[RepairKind.RECONCILE_FILE.value].applied is True
        assert by_kind[RepairKind.REPLAN_EXCLUDING.value].applied is True
        assert by_kind[RepairKind.REPAIR_LOG.value].applied is False

        assert any(
            a.approval_id == "app1" and a.status is ApprovalStatus.GRANTED
            for a in outcome.simulated_state.approvals
        )
        plan_by_id = {p.step_id: p.status.value for p in outcome.simulated_state.plan}
        assert plan_by_id["step_bad"] == "blocked"
        assert plan_by_id["step_good"] == "pending"


def test_load_repair_plan_errors_cleanly(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")

    with SQLiteStorage(":memory:") as _:
        try:
            load_repair_plan(missing)
            raise AssertionError("expected FileNotFoundError")
        except FileNotFoundError:
            pass
        try:
            load_repair_plan(bad)
            raise AssertionError("expected ValueError")
        except ValueError:
            pass
